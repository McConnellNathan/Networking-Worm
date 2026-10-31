#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <unistd.h>
#include <time.h>
#include <pthread.h>
#include <sys/wait.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <arpa/inet.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <net/if.h>
#include <ifaddrs.h>

#define DISCOVERY_PORT 31337
#define PING_PORT 31338
#define MAX_NEIGHBORS 64
#define BUF_SIZE 600

enum msg_type {
    MSG_HELLO = 0xC001,
    MSG_HELLO_ACK = 0xC002,
    MSG_PING = 0xC003,
    MSG_PONG = 0xC004,
};

#pragma pack(push, 1)
typedef struct {
    uint16_t type;
    uint16_t node_id;
    uint32_t seq;
} node_msg_t;
#pragma pack(pop)

typedef struct {
    struct in_addr addr;
    uint16_t node_id;
    time_t last_seen;
} neighbor_t;

static neighbor_t neighbors[MAX_NEIGHBORS];
static int neighbor_count = 0;
static pthread_mutex_t neighbor_lock = PTHREAD_MUTEX_INITIALIZER;
static uint16_t my_node_id;
static uint32_t seq_counter = 0;

static void add_neighbor(struct in_addr addr, uint16_t id)
{
    pthread_mutex_lock(&neighbor_lock);
    for (int i = 0; i < neighbor_count; i++) {
        if (neighbors[i].addr.s_addr == addr.s_addr) {
            neighbors[i].last_seen = time(NULL);
            pthread_mutex_unlock(&neighbor_lock);
            return;
        }
    }
    if (neighbor_count < MAX_NEIGHBORS) {
        neighbors[neighbor_count].addr = addr;
        neighbors[neighbor_count].node_id = id;
        neighbors[neighbor_count].last_seen = time(NULL);
        neighbor_count++;
        printf("[+] discovered node %u at %s\n", id, inet_ntoa(addr));
    }
    pthread_mutex_unlock(&neighbor_lock);
}

static int get_broadcast_addr(struct in_addr *out)
{
    struct ifaddrs *ifaddr, *ifa;
    if (getifaddrs(&ifaddr) == -1) return -1;
    for (ifa = ifaddr; ifa; ifa = ifa->ifa_next) {
        if (!ifa->ifa_addr || ifa->ifa_addr->sa_family != AF_INET) continue;
        if (ifa->ifa_flags & IFF_LOOPBACK) continue;
        if (!(ifa->ifa_flags & IFF_BROADCAST)) continue;
        if (!ifa->ifa_broadaddr) continue;
        *out = ((struct sockaddr_in *)ifa->ifa_broadaddr)->sin_addr;
        freeifaddrs(ifaddr);
        return 0;
    }
    freeifaddrs(ifaddr);
    return -1;
}

static void build_msg(node_msg_t *m, uint16_t type)
{
    m->type = htons(type);
    m->node_id = htons(my_node_id);
    m->seq = htonl(__sync_add_and_fetch(&seq_counter, 1));
}

static void send_discovery(int sock, struct in_addr bcast)
{
    node_msg_t msg;
    build_msg(&msg, MSG_HELLO);

    struct sockaddr_in dst = {0};
    dst.sin_family = AF_INET;
    dst.sin_port = htons(DISCOVERY_PORT);
    dst.sin_addr = bcast;

    sendto(sock, &msg, sizeof(msg), 0,
           (struct sockaddr *)&dst, sizeof(dst));
}

static void send_ping(int sock, struct in_addr target)
{
    node_msg_t msg;
    build_msg(&msg, MSG_PING);

    struct sockaddr_in dst = {0};
    dst.sin_family = AF_INET;
    dst.sin_port = htons(PING_PORT);
    dst.sin_addr = target;

    sendto(sock, &msg, sizeof(msg), 0,
           (struct sockaddr *)&dst, sizeof(dst));
    printf("[>] ping -> %s (seq=%u)\n",
           inet_ntoa(target), ntohl(msg.seq));
}

static int bind_udp(uint16_t port)
{
    int sock = socket(AF_INET, SOCK_DGRAM, 0);
    int yes = 1;
    setsockopt(sock, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes));

    struct sockaddr_in addr = {0};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = INADDR_ANY;
    addr.sin_port = htons(port);

    if (bind(sock, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        perror("bind");
        exit(1);
    }
    return sock;
}

static void *discovery_listener(void *arg)
{
    (void)arg;
    int sock = bind_udp(DISCOVERY_PORT);
    uint8_t buf[BUF_SIZE];

    for (;;) {
        struct sockaddr_in src;
        socklen_t slen = sizeof(src);
        ssize_t n = recvfrom(sock, buf, sizeof(buf), 0,
                             (struct sockaddr *)&src, &slen);
        if (n < (ssize_t)sizeof(node_msg_t)) continue;

        node_msg_t *m = (node_msg_t *)buf;

        uint16_t type = ntohs(m->type);
        uint16_t id = ntohs(m->node_id);
        if (id == my_node_id) continue;

        if (type == MSG_HELLO) {
            add_neighbor(src.sin_addr, id);
            node_msg_t ack;
            build_msg(&ack, MSG_HELLO_ACK);
            sendto(sock, &ack, sizeof(ack), 0,
                   (struct sockaddr *)&src, slen);
        } else if (type == MSG_HELLO_ACK) {
            add_neighbor(src.sin_addr, id);
        }
    }
    return NULL;
}

static void *ping_listener(void *arg)
{
    (void)arg;
    int sock = bind_udp(PING_PORT);
    uint8_t buf[BUF_SIZE];

    for (;;) {
        struct sockaddr_in src;
        socklen_t slen = sizeof(src);
        ssize_t n = recvfrom(sock, buf, sizeof(buf), 0,
                             (struct sockaddr *)&src, &slen);
        if (n < (ssize_t)sizeof(node_msg_t)) continue;

        node_msg_t *m = (node_msg_t *)buf;

        uint16_t type = ntohs(m->type);
        uint16_t id = ntohs(m->node_id);
        if (id == my_node_id) continue;

        if (type == MSG_PING) {
            printf("[<] ping from node %u @ %s (seq=%u)\n",
                   id, inet_ntoa(src.sin_addr), ntohl(m->seq));
            node_msg_t pong;
            build_msg(&pong, MSG_PONG);
            pong.seq = m->seq;
            sendto(sock, &pong, sizeof(pong), 0,
                   (struct sockaddr *)&src, slen);
        } else if (type == MSG_PONG) {
            printf("[<] pong from node %u @ %s (seq=%u)\n",
                   id, inet_ntoa(src.sin_addr), ntohl(m->seq));
        }
    }
    return NULL;
}

int main(int argc, char **argv)
{
    srand(time(NULL) ^ getpid());
    my_node_id = (uint16_t)(rand() & 0xFFFF);
    if (argc > 1) my_node_id = (uint16_t)atoi(argv[1]);

    printf("[*] node %u online\n", my_node_id);

    pthread_t t1, t2;
    pthread_create(&t1, NULL, discovery_listener, NULL);
    pthread_create(&t2, NULL, ping_listener, NULL);

    int sock = socket(AF_INET, SOCK_DGRAM, 0);
    int yes = 1;
    setsockopt(sock, SOL_SOCKET, SO_BROADCAST, &yes, sizeof(yes));

    struct in_addr bcast;
    if (get_broadcast_addr(&bcast) < 0) {
        fprintf(stderr, "[!] no broadcast iface, falling back to 255.255.255.255\n");
        bcast.s_addr = htonl(INADDR_BROADCAST);
    }
    printf("[*] broadcasting on %s\n", inet_ntoa(bcast));

    for (;;) {
        send_discovery(sock, bcast);
        sleep(2);

        pthread_mutex_lock(&neighbor_lock);
        int count = neighbor_count;
        neighbor_t snap[MAX_NEIGHBORS];
        memcpy(snap, neighbors, sizeof(neighbor_t) * count);
        pthread_mutex_unlock(&neighbor_lock);

        for (int i = 0; i < count; i++)
            send_ping(sock, snap[i].addr);

        sleep(3);
    }
}
