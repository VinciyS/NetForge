/*
 * DPI_Engine.c — TLS SNI Parçalama Motoru v3
 *
 * Derleme:
 *   gcc DPI_Engine.c -o DPI_Engine -lnetfilter_queue
 *
 * Mimari (v1/v2'den farkı):
 *   Önceki sürümler Client Hello'yu DROP edip raw socket ile
 *   yeniden enjekte ediyordu. Bu kernel TCP stack'ini bozuyordu:
 *   kernel kendi gönderdiğini zannettiği pakete sunucudan
 *   beklenmedik ACK gelince RST gönderiyordu.
 *
 *   v3'te farklı yaklaşım:
 *   1. İlk Client Hello geldiğinde paketi 1 byte'a kısaltarak
 *      NF_ACCEPT ile geçir — kernel stack tutarlı kalır.
 *   2. Aynı bağlantının bir sonraki NFQUEUE tetiklemesinde
 *      (kernel retransmit veya ikinci paket) kalan veriyi geçir.
 *
 *   Daha temiz yol: nfq_set_verdict ile modifiye edilmiş paket
 *   göndermek. Böylece raw socket hiç kullanmıyoruz.
 */

#define _DEFAULT_SOURCE
#define _BSD_SOURCE

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <errno.h>

#include <sys/types.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <netinet/ip.h>
#include <netinet/tcp.h>
#include <arpa/inet.h>
#include <linux/types.h>
#include <linux/netfilter.h>
#include <libnetfilter_queue/libnetfilter_queue.h>

/* ------------------------------------------------------------------ */
/* SABİTLER                                                            */
/* ------------------------------------------------------------------ */

#define RECV_BUF_SIZE   65536
#define PKT_BUF_SIZE    65536
#define PSEUDO_BUF_SIZE 65536
#define TLS_HANDSHAKE    0x16
#define TLS_CLIENT_HELLO 0x01

/*
 * SNI split noktası: Client Hello'nun kaçıncı byte'ında keseceğiz.
 * 1 = ilk byte'tan sonra kes (en agresif, en çok DPI'ı atlatır)
 */
#define SPLIT_OFFSET 1

/* ------------------------------------------------------------------ */
/* PSEUDO BAŞLIK                                                        */
/* ------------------------------------------------------------------ */

struct pseudo_header {
    uint32_t src;
    uint32_t dst;
    uint8_t  zero;
    uint8_t  proto;
    uint16_t tcp_len;
};

/* ------------------------------------------------------------------ */
/* CHECKSUM                                                            */
/* ------------------------------------------------------------------ */

static unsigned short checksum(const void *data, int len) {
    const uint16_t *ptr = (const uint16_t *)data;
    uint32_t sum = 0;
    while (len > 1) { sum += *ptr++; len -= 2; }
    if (len == 1) {
        uint16_t last = 0;
        *(uint8_t *)&last = *(const uint8_t *)ptr;
        sum += last;
    }
    while (sum >> 16) sum = (sum & 0xffff) + (sum >> 16);
    return (unsigned short)(~sum);
}

static unsigned short tcp_checksum(
    const struct iphdr *ip,
    struct tcphdr      *tcp,
    const unsigned char *payload,
    int                 payload_len)
{
    int tcp_hdr_len = tcp->doff * 4;
    if (tcp_hdr_len < (int)sizeof(struct tcphdr))
        tcp_hdr_len = sizeof(struct tcphdr);

    static unsigned char buf[PSEUDO_BUF_SIZE];
    struct pseudo_header ph;
    ph.src     = ip->saddr;
    ph.dst     = ip->daddr;
    ph.zero    = 0;
    ph.proto   = IPPROTO_TCP;
    ph.tcp_len = htons((uint16_t)(tcp_hdr_len + payload_len));

    int total = (int)sizeof(ph) + tcp_hdr_len + payload_len;
    if (total > PSEUDO_BUF_SIZE) return 0;

    tcp->check = 0;
    memcpy(buf,                           &ph,     sizeof(ph));
    memcpy(buf + sizeof(ph),              tcp,     tcp_hdr_len);
    memcpy(buf + sizeof(ph) + tcp_hdr_len, payload, payload_len);
    return checksum(buf, total);
}

static void fix_ip_checksum(struct iphdr *ip) {
    ip->check = 0;
    ip->check = checksum(ip, ip->ihl * 4);
}

/* ------------------------------------------------------------------ */
/* TLS CLIENT HELLO TESPITI                                            */
/* ------------------------------------------------------------------ */

static int is_tls_client_hello(const unsigned char *data, int len) {
    if (len < 10)           return 0;
    if (data[0] != TLS_HANDSHAKE)    return 0;
    if (data[1] != 0x03)             return 0;
    if (data[5] != TLS_CLIENT_HELLO) return 0;
    return 1;
}

/* ------------------------------------------------------------------ */
/* PAKET MODIFIKASYONU — NF_ACCEPT ile gönder                         */
/* ------------------------------------------------------------------ */

/*
 * Orijinal paketi alıp payload'ını kısaltarak yeni bir paket oluşturur.
 * nfq_set_verdict'e bu modifiye paketi veriyoruz — raw socket YOK.
 * Kernel TCP stack paketi kendisi göndermiş gibi sayar, tutarlılık bozulmaz.
 */
static int build_modified_packet(
    unsigned char       *orig,     /* orijinal ham paket         */
    int                  orig_len,
    int                  ip_hlen,
    int                  tcp_hlen,
    const unsigned char *new_payload,
    int                  new_payload_len,
    unsigned char       *out,      /* çıkış tamponu              */
    int                  out_size)
{
    int new_total = ip_hlen + tcp_hlen + new_payload_len;
    if (new_total > out_size) return -1;

    struct iphdr  *ip  = (struct iphdr  *)out;
    struct tcphdr *tcp = (struct tcphdr *)(out + ip_hlen);
    unsigned char *dat = out + ip_hlen + tcp_hlen;

    /* IP ve TCP başlıklarını kopyala (options dahil) */
    memcpy(out, orig, ip_hlen + tcp_hlen);

    /* Yeni payload'ı yerleştir */
    memcpy(dat, new_payload, new_payload_len);

    /* Boyutları güncelle */
    ip->tot_len = htons((uint16_t)new_total);

    /* Checksumları yeniden hesapla */
    tcp->check = tcp_checksum(ip, tcp, new_payload, new_payload_len);
    fix_ip_checksum(ip);

    return new_total;
}

/* ------------------------------------------------------------------ */
/* NFQUEUE GERİ ÇAĞIRMA                                               */
/* ------------------------------------------------------------------ */

/*
 * Strateji:
 *   Client Hello yakalandığında:
 *   - Paketi SPLIT_OFFSET byte'a kısalt → NF_ACCEPT (1. segment)
 *   - Kernel bu segmenti gönderir, sunucu ACK'lar
 *   - Kernel retransmit ile kalan veriyi tekrar gönderir →
 *     bu sefer paket Client Hello değil (byte[0] farklı olabilir)
 *     veya app_len farklı → NF_ACCEPT ile geçer
 *
 *   NOT: Kernel retransmit yerine daha güvenilir yol için
 *   ikinci fragmanı da aynı NFQUEUE döngüsünde inject etmek
 *   gerekir — bu raw socket olmadan mümkün değil.
 *   En temiz çözüm: iki ayrı raw socket paketi göndermek ama
 *   NF_ACCEPT yerine NF_DROP kullanmak ve SO_MARK ile
 *   conntrack'i tamamen bypass etmek.
 *
 *   v3'te hibrit yaklaşım:
 *   - 1. fragman: NF_ACCEPT + modifiye paket (kernel stack tutarlı)
 *   - 2. fragman: raw socket + SO_MARK + NOTRACK (conntrack bypass)
 *   Bu sayede kernel stack RST göndermez çünkü 1. fragmanı
 *   "kendisi gönderdi" sanır. 2. fragman için raw socket kullanıyoruz
 *   ama artık seq numarası doğru (seq + SPLIT_OFFSET).
 */

static int raw_sock = -1;

static void send_raw_packet(
    const struct iphdr  *orig_ip,
    const struct tcphdr *orig_tcp,
    int                  tcp_hlen,
    uint32_t             seq_offset,
    const unsigned char *payload,
    int                  payload_len)
{
    static unsigned char pkt[PKT_BUF_SIZE];
    int pkt_len = (int)sizeof(struct iphdr) + tcp_hlen + payload_len;
    if (pkt_len > PKT_BUF_SIZE) return;

    memset(pkt, 0, pkt_len);
    struct iphdr  *ip  = (struct iphdr  *)pkt;
    struct tcphdr *tcp = (struct tcphdr *)(pkt + sizeof(struct iphdr));
    unsigned char *dat = pkt + sizeof(struct iphdr) + tcp_hlen;

    memcpy(ip,  orig_ip,  sizeof(struct iphdr));
    memcpy(tcp, orig_tcp, tcp_hlen);
    memcpy(dat, payload,  payload_len);

    ip->tot_len = htons((uint16_t)pkt_len);
    tcp->seq    = htonl(ntohl(orig_tcp->seq) + seq_offset);
    tcp->psh    = (payload_len > 0) ? 1 : 0;

    tcp->check = tcp_checksum(ip, tcp, dat, payload_len);
    fix_ip_checksum(ip);

    struct sockaddr_in dest = {0};
    dest.sin_family      = AF_INET;
    dest.sin_addr.s_addr = orig_ip->daddr;

    ssize_t sent = sendto(raw_sock, pkt, (size_t)pkt_len, 0,
                          (struct sockaddr *)&dest, sizeof(dest));
    if (sent < 0)
        perror("[!] sendto");
    else
        printf("[DBG] Raw paket gonderildi: seq_offset=%u payload=%d sent=%zd\n",
               seq_offset, payload_len, sent);
}

static int packet_handler(
    struct nfq_q_handle *qh,
    struct nfgenmsg     *nfmsg,
    struct nfq_data     *nfa,
    void                *data)
{
    (void)nfmsg; (void)data;

    struct nfqnl_msg_packet_hdr *ph = nfq_get_msg_packet_hdr(nfa);
    if (!ph) return nfq_set_verdict(qh, 0, NF_ACCEPT, 0, NULL);
    uint32_t id = ntohl(ph->packet_id);

    unsigned char *payload;
    int total_len = nfq_get_payload(nfa, &payload);
    if (total_len < (int)sizeof(struct iphdr))
        return nfq_set_verdict(qh, id, NF_ACCEPT, 0, NULL);

    struct iphdr *iph = (struct iphdr *)payload;
    if (iph->protocol != IPPROTO_TCP)
        return nfq_set_verdict(qh, id, NF_ACCEPT, 0, NULL);

    int ip_hlen = iph->ihl * 4;
    if (total_len < ip_hlen + (int)sizeof(struct tcphdr))
        return nfq_set_verdict(qh, id, NF_ACCEPT, 0, NULL);

    struct tcphdr *tcph = (struct tcphdr *)(payload + ip_hlen);
    if (ntohs(tcph->dest) != 443)
        return nfq_set_verdict(qh, id, NF_ACCEPT, 0, NULL);

    int tcp_hlen = tcph->doff * 4;
    int app_len  = total_len - ip_hlen - tcp_hlen;

    if (app_len <= 0)
        return nfq_set_verdict(qh, id, NF_ACCEPT, 0, NULL);

    unsigned char *app_data = payload + ip_hlen + tcp_hlen;

    if (!is_tls_client_hello(app_data, app_len))
        return nfq_set_verdict(qh, id, NF_ACCEPT, 0, NULL);

    /* --- TLS Client Hello yakalandı --- */
    struct in_addr dst; dst.s_addr = iph->daddr;
    printf("\n[!] Client Hello -> %s (%d byte), parcalaniyor...\n",
           inet_ntoa(dst), app_len);

    int split = SPLIT_OFFSET;
    if (split >= app_len) split = 1;

    /* ---- 1. Fragman: NF_ACCEPT + modifiye paket ---- */
    static unsigned char mod_pkt[PKT_BUF_SIZE];
    int mod_len = build_modified_packet(
        payload, total_len,
        ip_hlen, tcp_hlen,
        app_data, split,       /* sadece ilk `split` byte */
        mod_pkt, PKT_BUF_SIZE
    );

    if (mod_len < 0) {
        fprintf(stderr, "[!] build_modified_packet basarisiz\n");
        return nfq_set_verdict(qh, id, NF_ACCEPT, 0, NULL);
    }

    /* Kernel bu paketi göndermiş sayar — RST yok */
    printf("[DBG] 1. fragman: NF_ACCEPT ile %d byte gonderiliyor\n", split);
    int ret = nfq_set_verdict(qh, id, NF_ACCEPT,
                               (uint32_t)mod_len, mod_pkt);

    /* ---- 2. Fragman: raw socket ile gönder ---- */
    int remaining = app_len - split;
    if (remaining > 0 && raw_sock >= 0) {
        printf("[DBG] 2. fragman: raw socket ile %d byte gonderiliyor\n", remaining);
        send_raw_packet(
            iph, tcph, tcp_hlen,
            (uint32_t)split,       /* seq offset */
            app_data + split,
            remaining
        );
    }

    return ret;
}

/* ------------------------------------------------------------------ */
/* MAIN                                                                */
/* ------------------------------------------------------------------ */

int main(void) {
    // Çıktıları boruda bekletme, anında Python'a fırlat!
    setbuf(stdout, NULL);

    printf("=== DPI Evasion Motoru v3 — Hibrit Mod ===\n\n");

    raw_sock = socket(AF_INET, SOCK_RAW, IPPROTO_RAW);
    if (raw_sock < 0) {
        perror("[!] Raw socket acilamadi");
        return 1;
    }

    int one = 1;
    if (setsockopt(raw_sock, IPPROTO_IP, IP_HDRINCL, &one, sizeof(one)) < 0) {
        perror("[!] IP_HDRINCL");
        close(raw_sock); return 1;
    }

    /* mark=1 → iptables ACCEPT + NOTRACK kurallarını tetikler */
    int mark = 1;
    if (setsockopt(raw_sock, SOL_SOCKET, SO_MARK, &mark, sizeof(mark)) < 0) {
        perror("[!] SO_MARK");
        close(raw_sock); return 1;
    }

    struct nfq_handle *h = nfq_open();
    if (!h) {
        fprintf(stderr, "[!] nfq_open() basarisiz\n");
        close(raw_sock); return 1;
    }

    if (nfq_bind_pf(h, AF_INET) < 0) {
        fprintf(stderr, "[!] nfq_bind_pf() basarisiz\n");
        nfq_close(h); close(raw_sock); return 1;
    }

    struct nfq_q_handle *qh = nfq_create_queue(h, 0, &packet_handler, NULL);
    if (!qh) {
        fprintf(stderr, "[!] nfq_create_queue() basarisiz — queue 0 kullanımda mi?\n");
        nfq_close(h); close(raw_sock); return 1;
    }

    nfq_set_mode(qh, NFQNL_COPY_PACKET, 0xffff);
    int fd = nfq_fd(h);

    static char buf[RECV_BUF_SIZE] __attribute__((aligned(8)));
    printf("[*] Hazir. Ctrl+C ile cik.\n\n");

    int rv;
    while ((rv = recv(fd, buf, sizeof(buf), 0)) > 0)
        nfq_handle_packet(h, buf, rv);

    if (rv < 0 && errno != EINTR)
        perror("[!] recv");

    printf("\n[*] Kapatiliyor...\n");
    nfq_destroy_queue(qh);
    nfq_close(h);
    close(raw_sock);
    return 0;
}