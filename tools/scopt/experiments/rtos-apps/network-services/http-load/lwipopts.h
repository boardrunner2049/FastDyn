#define NO_SYS 1
#define SYS_LIGHTWEIGHT_PROT 0
#define LWIP_SOCKET 0
#define LWIP_NETCONN 0
#define LWIP_NETIF_LOOPBACK 1
#define LWIP_HAVE_LOOPIF 1
#define LWIP_TCP 1
#define LWIP_IPV4 1
#define LWIP_IPV6 0
#define LWIP_ARP 0
#define LWIP_ETHERNET 0
#define LWIP_DHCP 0
#define LWIP_DNS 0
#define LWIP_STATS 0
#define MEM_SIZE (256 * 1024)
#define LWIP_HTTPD_SUPPORT_11_KEEPALIVE 1
#define LWIP_RAND() ((unsigned int)xTaskGetTickCount())
#define MEM_ALIGNMENT 8
#define MEMP_NUM_TCP_PCB 48
#define MEMP_NUM_TCP_SEG 256
#define MEMP_NUM_PBUF 256
#define PBUF_POOL_SIZE 256
#define TCP_MSS 1460
