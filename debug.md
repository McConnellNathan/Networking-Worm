testrunner@tester:~/Desktop/wormLab/Networking-Worm$ make check-host
libvirt: XML-RPC error : Failed to connect socket to '/var/run/libvirt/libvirt-sock': Permission denied
[PREFLIGHT FAIL] Unable to connect to libvirt at 'qemu:///system': Failed to connect socket to '/var/run/libvirt/libvirt-sock': Permission denied
make: *** [Makefile:45: check-host] Error 1
testrunner@tester:~/Desktop/wormLab/Networking-Worm$ make experiment 
Host is not set up; running 'make setup' (uses sudo).
Installing host dependencies and configuring libvirt...
Hit:1 http://security.ubuntu.com/ubuntu resolute-security InRelease
Hit:2 http://us.archive.ubuntu.com/ubuntu resolute InRelease       
Hit:3 http://us.archive.ubuntu.com/ubuntu resolute-updates InRelease
Hit:4 http://us.archive.ubuntu.com/ubuntu resolute-backports InRelease
Reading package lists... Done
Reading package lists... Done
Building dependency tree... Done
Reading state information... Done
qemu-system-x86 is already the newest version (1:10.2.1+ds-1ubuntu3.3).
qemu-utils is already the newest version (1:10.2.1+ds-1ubuntu3.3).
libvirt-daemon-system is already the newest version (12.0.0-1ubuntu5.6).
libvirt-clients is already the newest version (12.0.0-1ubuntu5.6).
python3-libvirt is already the newest version (12.0.0-1build1).
guestfs-tools is already the newest version (1.54.0-2ubuntu1).
curl is already the newest version (8.18.0-1ubuntu2.8).
podman is already the newest version (5.7.0+ds2-3build1).
python3-matplotlib is already the newest version (3.10.7+dfsg1-2build1).
Solving dependencies... Done
The following packages were automatically installed and are no longer required:
  python3-pip-whl python3-setuptools-whl
Use 'sudo apt autoremove' to remove them.
0 upgraded, 0 newly installed, 0 to remove and 68 not upgraded.
Synchronizing state of libvirtd.service with SysV service script with /usr/lib/systemd/systemd-sysv-install.
Executing: /usr/lib/systemd/systemd-sysv-install enable libvirtd
Verified existing base image; no image changes made.
Setup finished but the host is still not ready. Run 'make check-host' to see why.
make: *** [Makefile:51: ensure-host] Error 1
testrunner@tester:~/Desktop/wormLab/Networking-Worm$ make check-host 
libvirt: XML-RPC error : Failed to connect socket to '/var/run/libvirt/libvirt-sock': Permission denied
[PREFLIGHT FAIL] Unable to connect to libvirt at 'qemu:///system': Failed to connect socket to '/var/run/libvirt/libvirt-sock': Permission denied
make: *** [Makefile:45: check-host] Error 1
testrunner@tester:~/Desktop/wormLab/Networking-Worm$ 
