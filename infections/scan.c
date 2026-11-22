/* Discovery infection: scan. A local-subnet TCP connect-scan.
 *
 * Distilled from the project's proto.c research worm, with the payload and
 * file delivery removed. This program discovers which candidate endpoints are
 * live by making a real, non-blocking TCP connection to each and reporting the
 * ones that accept. It never delivers anything: the node reads `infect`
 * lines and sends the benign infection notice itself.
 *
 * The node writes text lines to stdin:  infected / candidate <ip> <port> ... / go
 * This program answers on stdout:        probe <ip> <port>   (every probe)
 *                                        infect <ip> <port>  (open ones)
 *
 * It opens sockets only to probe; it reads no files and sends no payload.
 */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include <errno.h>
#include <arpa/inet.h>
#include <sys/socket.h>
#include <sys/select.h>
#include <netinet/in.h>

#define PROBE_TIMEOUT_MS 300

/* Real non-blocking TCP connect probe. Returns 1 if the port accepts. */
static int port_open(const char *ip, int port)
{
    int sock = socket(AF_INET, SOCK_STREAM, 0);
    if (sock < 0)
        return 0;

    int flags = fcntl(sock, F_GETFL, 0);
    fcntl(sock, F_SETFL, flags | O_NONBLOCK);

    struct sockaddr_in dst;
    memset(&dst, 0, sizeof(dst));
    dst.sin_family = AF_INET;
    dst.sin_port = htons((uint16_t)port);
    if (inet_pton(AF_INET, ip, &dst.sin_addr) != 1) {
        close(sock);
        return 0;
    }

    int ret = connect(sock, (struct sockaddr *)&dst, sizeof(dst));
    if (ret == 0) {
        close(sock);
        return 1;
    }
    if (errno != EINPROGRESS) {
        close(sock);
        return 0;
    }

    fd_set wset;
    FD_ZERO(&wset);
    FD_SET(sock, &wset);
    struct timeval tv;
    tv.tv_sec = PROBE_TIMEOUT_MS / 1000;
    tv.tv_usec = (PROBE_TIMEOUT_MS % 1000) * 1000;
    if (select(sock + 1, NULL, &wset, NULL, &tv) <= 0) {
        close(sock);
        return 0;
    }

    int err = 0;
    socklen_t elen = sizeof(err);
    getsockopt(sock, SOL_SOCKET, SO_ERROR, &err, &elen);
    close(sock);
    return err == 0;
}

int main(void)
{
    char line[256];
    while (fgets(line, sizeof line, stdin) != NULL) {
        line[strcspn(line, "\r\n")] = '\0';
        char ip[64];
        int port = 0;
        if (sscanf(line, "candidate %63s %d", ip, &port) == 2 && port > 0) {
            printf("probe %s %d\n", ip, port);
            fflush(stdout);
            if (port_open(ip, port)) {
                printf("infect %s %d\n", ip, port);
                fflush(stdout);
            }
        }
    }
    return 0;
}
