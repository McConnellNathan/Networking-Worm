#!/usr/bin/env bash
# Explicit host provisioning only; unit tests replace all privileged commands.
# Disable tracing before any password is read, even when invoked with bash -x.
set +x
set -euo pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_PATH="${SCRIPT_DIR}/../config/vm.toml"
IMAGE_URL=""
IMAGE_SHA256=""

usage() {
    echo "Usage: $0 --image-url HTTPS_URL --sha256 VERIFIED_SHA256 [--config PATH]"
    echo "Verify Fedora's signed CHECKSUM first; see containment/host/README.md."
}
while (($#)); do
    case "$1" in
        --image-url|--sha256|--config)
            if (($# < 2)); then usage >&2; exit 2; fi
            case "$1" in
                --image-url) IMAGE_URL="$2" ;;
                --sha256) IMAGE_SHA256="$2" ;;
                --config) CONFIG_PATH="$2" ;;
            esac
            shift 2 ;;
        --help|-h) usage; exit 0 ;;
        *) usage >&2; exit 2 ;;
    esac
done
if [[ "$IMAGE_URL" != https://* || ! "$IMAGE_SHA256" =~ ^[[:xdigit:]]{64}$ ]]; then
    echo "An HTTPS image URL and a verified 64-digit SHA256 are required." >&2
    exit 2
fi

# Reuse shared TOML validation; pass paths as argv, never interpolate Python code.
CONFIG_VALUES=$(python3 - "$SCRIPT_DIR" "$CONFIG_PATH" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from preflight import load_vm_config
config = load_vm_config(sys.argv[2])["vm"]
for key in ("base_image_path", "storage_dir"):
    value = config.get(key)
    if not isinstance(value, str) or not Path(value).is_absolute() or any(c in value for c in "\n\r\x00"):
        raise SystemExit(f"Invalid absolute path: vm.{key}")
    if Path(value) == Path("/"):
        raise SystemExit(f"Refusing filesystem root for vm.{key}")
    print(value)
PY
)
mapfile -t CONFIG_FIELDS <<< "$CONFIG_VALUES"
BASE_IMAGE_PATH="${CONFIG_FIELDS[0]}"
STORAGE_DIR="${CONFIG_FIELDS[1]}"
RECEIPT_PATH="${BASE_IMAGE_PATH}.sha256"

configure_storage() {
    sudo mkdir -p -- "$STORAGE_DIR" "$(dirname "$BASE_IMAGE_PATH")"
    # Libvirt adjusts disk ownership, but its QEMU user still needs search
    # permission on every parent directory, including the base-image path.
    python3 - "$STORAGE_DIR" "$BASE_IMAGE_PATH" <<'PY'
import stat, sys
from pathlib import Path
for configured in map(Path, sys.argv[1:]):
    for parent in (configured.parent, *configured.parent.parents):
        if not parent.is_dir() or not parent.stat().st_mode & stat.S_IXOTH:
            raise SystemExit(f"Parent directory lacks search permission for libvirt QEMU: {parent}")
PY
    # Do not recursively change ownership of existing VM disks.
    # Keep owner/group management and setgid inheritance; others get search only.
    sudo chown "$USER:libvirt" "$STORAGE_DIR"
    sudo chmod 2771 "$STORAGE_DIR"
    if command -v restorecon >/dev/null 2>&1; then
        sudo restorecon "$STORAGE_DIR"
    fi
}

# An old/partial installation is never silently accepted or overwritten.
if [[ -e "$BASE_IMAGE_PATH" || -L "$BASE_IMAGE_PATH" ]]; then
    python3 - "$BASE_IMAGE_PATH" "$RECEIPT_PATH" <<'PY'
import hashlib, re, sys
from pathlib import Path
image, receipt = map(Path, sys.argv[1:])
if any(p.is_symlink() or not p.is_file() for p in (image, receipt)):
    raise SystemExit("Existing image needs a regular image and verified checksum receipt; refusing reuse.")
expected = receipt.read_text(encoding="ascii").strip()
with image.open("rb") as stream:
    actual = hashlib.file_digest(stream, "sha256").hexdigest()
if not re.fullmatch(r"[0-9a-fA-F]{64}", expected) or actual != expected.lower():
    raise SystemExit("Existing base-image checksum mismatch; refusing reuse.")
PY
    configure_storage
    echo "Verified existing base image; no image changes made."
    exit 0
fi
if [[ -e "$RECEIPT_PATH" || -L "$RECEIPT_PATH" ]]; then
    echo "A receipt exists without its image; inspect the incomplete installation." >&2
    exit 1
fi

# Read only os-release data fields; do not execute its contents as shell code.
OS_RELEASE_FILE="${HOST_OS_RELEASE:-/etc/os-release}"
if [[ ! -f "$OS_RELEASE_FILE" ]]; then
    echo "Cannot identify host distribution: missing $OS_RELEASE_FILE" >&2
    exit 1
fi
host_id=""
host_id_like=""
while IFS='=' read -r key value; do
    value="${value#\"}"; value="${value%\"}"
    value="${value#\'}"; value="${value%\'}"
    case "$key" in
        ID) host_id="$value" ;;
        ID_LIKE) host_id_like="$value" ;;
    esac
done < "$OS_RELEASE_FILE"
case "$host_id" in
    ubuntu|debian) package_manager=apt ;;
    fedora) package_manager=dnf ;;
    *)
        if [[ " $host_id_like " =~ [[:space:]]debian[[:space:]]|[[:space:]]ubuntu[[:space:]] ]]; then
            package_manager=apt
        elif [[ " $host_id_like " =~ [[:space:]]fedora[[:space:]] ]]; then
            package_manager=dnf
        else
            echo "Unsupported host distribution: ${host_id:-unknown}" >&2
            exit 1
        fi ;;
esac
if ! command -v "$package_manager" >/dev/null 2>&1; then
    echo "Required host package manager '$package_manager' is unavailable." >&2
    exit 1
fi

WORK_DIR=$(mktemp -d)
PUBLISH_TEMP=""
cleanup() {
    if [[ -n "$PUBLISH_TEMP" ]]; then sudo rm -f -- "$PUBLISH_TEMP"; fi
    rm -rf -- "$WORK_DIR"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Download as the invoking user and validate before running an image customizer.
echo "Downloading and verifying the Fedora base image..."
curl --fail --location --proto '=https' --proto-redir '=https' \
    --output "$WORK_DIR/base.qcow2" "$IMAGE_URL"
python3 - "$WORK_DIR/base.qcow2" "$IMAGE_SHA256" <<'PY'
import hashlib, sys
with open(sys.argv[1], "rb") as stream:
    actual = hashlib.file_digest(stream, "sha256").hexdigest()
if actual != sys.argv[2].lower():
    raise SystemExit("Downloaded image SHA256 mismatch; no image will be installed.")
PY

# The script must be explicitly run by the operator; tests use inert doubles.
echo "Installing host dependencies and configuring libvirt..."
if [[ "$package_manager" == apt ]]; then
    sudo apt update
    sudo apt install -y qemu-kvm qemu-utils libvirt-daemon-system libvirt-clients \
        python3-libvirt guestfs-tools
else
    sudo dnf install -y qemu-kvm qemu-img libvirt-daemon-kvm libvirt-client \
        python3-libvirt guestfs-tools
    for required_command in qemu-system-x86_64 qemu-img virsh virt-customize; do
        if ! command -v "$required_command" >/dev/null 2>&1; then
            echo "Fedora host package installation did not provide $required_command." >&2
            exit 1
        fi
    done
fi
sudo usermod -aG libvirt,kvm "$USER"
if [[ "$package_manager" == apt ]]; then
    sudo systemctl enable --now libvirtd
else
    sudo systemctl enable --now virtqemud.socket virtlogd.socket virtlockd.socket
fi
configure_storage

PASSWORD_FILE="$WORK_DIR/password"
read -r -s -p "Enter root password for the Fedora serial console: " ROOT_PASS
printf '\n'
if [[ -z "$ROOT_PASS" ]]; then echo "An empty password is not permitted." >&2; exit 1; fi
printf '%s\n' "$ROOT_PASS" > "$PASSWORD_FILE"
unset ROOT_PASS
# umask 077 and the private work directory keep the password file mode at 0600.
GUEST_DIR="${SCRIPT_DIR}/../guest"
CUSTOMIZE_ARGS=(
    --no-network
    -a "$WORK_DIR/base.qcow2"
    --root-password "file:$PASSWORD_FILE"
    --run-command 'echo "LANG=en_US.UTF-8" > /etc/locale.conf'
    --run-command 'touch /etc/sysconfig/firstboot'
    --run-command 'mkdir -p /etc/containment'
    --write '/etc/containment/mode:experiment'
    --chmod '0644:/etc/containment/mode'
)
if [[ -d "$GUEST_DIR" ]]; then
    if [[ -f "${GUEST_DIR}/guest_control.py" ]]; then
        CUSTOMIZE_ARGS+=(
            --copy-in "${GUEST_DIR}/guest_control.py:/usr/local/bin/"
            --chmod '0755:/usr/local/bin/guest_control.py'
            --run-command 'ln -sf /usr/local/bin/guest_control.py /usr/local/bin/guest-control && ln -sf /usr/local/bin/guest_control.py /usr/local/bin/containment-guest-control'
        )
    elif [[ -f "${GUEST_DIR}/containment-guest-control" ]]; then
        CUSTOMIZE_ARGS+=(
            --copy-in "${GUEST_DIR}/containment-guest-control:/usr/local/bin/"
            --chmod '0755:/usr/local/bin/containment-guest-control'
        )
    fi
    if [[ -f "${GUEST_DIR}/containment-experiment.service" ]]; then
        CUSTOMIZE_ARGS+=(
            --copy-in "${GUEST_DIR}/containment-experiment.service:/etc/systemd/system/"
            --chmod '0644:/etc/systemd/system/containment-experiment.service'
        )
    fi
    if [[ -f "${GUEST_DIR}/provision.sh" ]]; then
        CUSTOMIZE_ARGS+=(
            --copy-in "${GUEST_DIR}/provision.sh:/root/"
            --chmod '0755:/root/provision.sh'
        )
    fi
fi
if [[ -d "${SCRIPT_DIR}/../../containers" ]]; then
    CONTAINERS_DIR="$(cd "${SCRIPT_DIR}/../../containers" && pwd)"
    CUSTOMIZE_ARGS+=(
        --copy-in "${CONTAINERS_DIR}:/root/"
    )
fi
CUSTOMIZE_ARGS+=(
    --run-command 'systemctl disable initial-setup.service initial-setup-text.service 2>/dev/null || true'
    --run-command 'systemctl disable containment-experiment.service 2>/dev/null || true'
    --uninstall cloud-init
)
virt-customize "${CUSTOMIZE_ARGS[@]}"
rm -f -- "$PASSWORD_FILE"
python3 - "$WORK_DIR/base.qcow2" "$WORK_DIR/base.sha256" <<'PY'
import hashlib, sys
with open(sys.argv[1], "rb") as stream:
    digest = hashlib.file_digest(stream, "sha256").hexdigest()
with open(sys.argv[2], "w", encoding="ascii") as receipt:
    receipt.write(digest + "\n")
PY

publish_file() {
    # Stage on the destination filesystem, then link without replacing a target.
    # An interruption between image and receipt publication leaves a refused,
    # incomplete installation rather than an implicitly trusted base image.
    PUBLISH_TEMP=$(sudo mktemp "$(dirname "$2")/.base.XXXXXX")
    sudo install -m 0644 -- "$1" "$PUBLISH_TEMP"
    sudo ln -- "$PUBLISH_TEMP" "$2"
    sudo rm -f -- "$PUBLISH_TEMP"
    PUBLISH_TEMP=""
}
publish_file "$WORK_DIR/base.qcow2" "$BASE_IMAGE_PATH"
publish_file "$WORK_DIR/base.sha256" "$RECEIPT_PATH"
if command -v restorecon >/dev/null 2>&1; then
    sudo restorecon "$BASE_IMAGE_PATH" "$RECEIPT_PATH"
fi
echo "Host setup complete. Log out and back in to refresh group membership."
