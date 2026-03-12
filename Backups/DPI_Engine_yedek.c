// --- GİZLİ AĞ YAPILARINI AÇAN MAKROLAR ---
#define _DEFAULT_SOURCE
#define _BSD_SOURCE

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/types.h>     // Temel UNIX veri tipleri için
#include <netinet/in.h>
#include <linux/types.h>
#include <linux/netfilter.h>
#include <libnetfilter_queue/libnetfilter_queue.h>
#include <netinet/ip.h>
#include <netinet/tcp.h>   // tcphdr
#include <arpa/inet.h>
#include <sys/socket.h>

int raw_sock;

struct pseudo_header {
    u_int32_t source_address;
    u_int32_t dest_address;
    u_int8_t placeholder;
    u_int8_t protocol;
    u_int16_t tcp_length;
};

// 1. Temel Mühürleme (Checksum) Algoritması
unsigned short csum(unsigned short *ptr, int nbytes) {
    register long sum;
    unsigned short oddbyte;
    register short answer;
    sum = 0;
    while (nbytes > 1) {
        sum += *ptr++;
        nbytes -= 2;
    }
    if (nbytes == 1) {
        oddbyte = 0;
        // u_char yerine evrensel olan unsigned char kullanıyoruz:
        *((unsigned char*)&oddbyte) = *(unsigned char*)ptr;
        sum += oddbyte;
    }
    sum = (sum >> 16) + (sum & 0xffff);
    sum = sum + (sum >> 16);
    answer = (short)~sum;
    return (answer);
}

// 2. YENİ: TCP'nin Özel Mühürleme (Sahte Başlık) Algoritması
unsigned short calculate_tcp_checksum(struct iphdr *ip, struct tcphdr *tcp, unsigned char *payload, int payload_len) {
    char pseudogram[4096];
    struct pseudo_header psh;

    // Sahte başlığı dolduruyoruz (Nereden nereye gidiyor?)
    psh.source_address = ip->saddr;
    psh.dest_address = ip->daddr;
    psh.placeholder = 0;
    psh.protocol = IPPROTO_TCP;
    psh.tcp_length = htons(sizeof(struct tcphdr) + payload_len);

    int psize = sizeof(struct pseudo_header) + sizeof(struct tcphdr) + payload_len;

    // 1. Sahte başlığı belleğe koy
    memcpy(pseudogram, (char*)&psh, sizeof(struct pseudo_header));
    
    // 2. TCP Başlığını koy (Ama kopyalamadan önce üzerindeki eski mührü '0' yapmalıyız!)
    tcp->check = 0; 
    memcpy(pseudogram + sizeof(struct pseudo_header), tcp, sizeof(struct tcphdr));
    
    // 3. Asıl veriyi (Payload) koy
    memcpy(pseudogram + sizeof(struct pseudo_header) + sizeof(struct tcphdr), payload, payload_len);

    // Hepsinin toplam özetini al
    return csum((unsigned short*)pseudogram, psize);
}

void inject_fragmented_packets(struct iphdr *orig_ip, struct tcphdr *orig_tcp, unsigned char *app_data, int app_data_len) {
    
    // --- 1. ÖNCÜ PAKET (Sadece 1 Byte) ---
    char packet1[4096];
    memset(packet1, 0, 4096);

    struct iphdr *ip1 = (struct iphdr *)packet1;
    struct tcphdr *tcp1 = (struct tcphdr *)(packet1 + sizeof(struct iphdr));
    memcpy(ip1, orig_ip, sizeof(struct iphdr));
    memcpy(tcp1, orig_tcp, sizeof(struct tcphdr));

    unsigned char *data1 = packet1 + sizeof(struct iphdr) + sizeof(struct tcphdr);
    data1[0] = app_data[0];

    // Boyutu Güncelle // PSH bayrağını temizlemek için Bitsel VE (&) işlemi kullanıyoruz.
    tcp1->psh = 0;
     
    ip1->check = csum((unsigned short *)packet1, sizeof(struct iphdr)); // Boyutu Güncelle

    // ZAMANINDA EKSİK OLAN O SİHİRLİ MÜHÜRLER:
    tcp1->check = calculate_tcp_checksum(ip1, tcp1, data1, 1);
    ip1->check = 0;
    ip1->check = csum((unsigned short *)packet1, sizeof(struct iphdr));


    // --- 2. TAKİPÇİ PAKET (Geri Kalan Veri) ---
    char packet2[4096];
    memset(packet2, 0, 4096);

    struct iphdr *ip2 = (struct iphdr *)packet2;
    struct tcphdr *tcp2 = (struct tcphdr *)(packet2 + sizeof(struct iphdr));
    memcpy(ip2, orig_ip, sizeof(struct iphdr));
    memcpy(tcp2, orig_tcp, sizeof(struct tcphdr));

    int remaining_len = app_data_len - 1;
    unsigned char *data2 = packet2 + sizeof(struct iphdr) + sizeof(struct tcphdr);
    memcpy(data2, app_data + 1, remaining_len);

    // Boyutu Güncelle
    ip2->tot_len = htons(sizeof(struct iphdr) + sizeof(struct tcphdr) + remaining_len);

    // Kritik: İkinci paketin sırasını 1 kaydır
    tcp2->seq = htonl(ntohl(orig_tcp->seq) + 1);

    // MÜHÜRLERİ BAS
    tcp2->check = calculate_tcp_checksum(ip2, tcp2, data2, remaining_len);
    ip2->check = 0;
    ip2->check = csum((unsigned short *)packet2, sizeof(struct iphdr));


    // --- 3. AĞA ENJEKSİYON ---
    struct sockaddr_in dest;
    dest.sin_family = AF_INET;
    dest.sin_addr.s_addr = orig_ip->daddr;

    sendto(raw_sock, packet1, ntohs(ip1->tot_len), 0, (struct sockaddr *)&dest, sizeof(dest));
    sendto(raw_sock, packet2, ntohs(ip2->tot_len), 0, (struct sockaddr *)&dest, sizeof(dest));
    printf("[+] Paketler mühürlendi ve sansür duvarının altından sızdırıldı!\n");
}

static int cb(struct nfq_q_handle *qh, struct nfgenmsg *nfmsg, struct nfq_data *nfa, void *data) {
    int id = 0;
    struct nfqnl_msg_packet_hdr *ph;
    unsigned char *payload;
    int total_len;

    ph = nfq_get_msg_packet_hdr(nfa);
    if (ph) {
        id = ntohl(ph->packet_id);
    }

    total_len = nfq_get_payload(nfa, &payload);
    
    if (total_len >= sizeof(struct iphdr)) {
        struct iphdr *iph = (struct iphdr *)payload;
        
        if (iph->protocol == IPPROTO_TCP) {
            int ip_header_len = iph->ihl * 4;
            struct tcphdr *tcph = (struct tcphdr *)(payload + ip_header_len);
            int dest_port = ntohs(tcph->dest);
            
            if (dest_port == 443) {
                int tcp_header_len = tcph->doff * 4;
                int app_data_len = total_len - ip_header_len - tcp_header_len;
                
                // SADECE 443 (HTTPS) PORTUNA GİDEN PAKETLER
                if (dest_port == 443) {
                    int tcp_header_len = tcph->doff * 4;
                    int app_data_len = total_len - ip_header_len - tcp_header_len;
    
                    if (app_data_len > 10) { 
                     unsigned char *app_data = payload + ip_header_len + tcp_header_len;
        
                     // --- TLS FARKINDALIĞI (Zihinsel Filtre) ---
                     // Sadece "Client Hello" (SNI barındıran ilk tanışma) paketlerini arıyoruz.
                     // 0x16 = Handshake, 0x01 = Client Hello
                      if (app_data[0] == 0x16 && app_data[5] == 0x01) {
            
                        struct in_addr dst_ip;
                        dst_ip.s_addr = iph->daddr;
            
                        printf("\n[!] SNI TESPİT EDİLDİ: Hedef %s\n", inet_ntoa(dst_ip));
                        printf("[*] Yalnızca bu zararlı paket parçalanıyor... (Boyut: %d byte)\n", app_data_len);
            
                        // Paranoyayı bıraktık, sadece tetikleyici unsuru parçalıyoruz
                        inject_fragmented_packets(iph, tcph, app_data, app_data_len);
            
                        return nfq_set_verdict(qh, id, NF_DROP, 0, NULL);
                      }
                    }
                }
            }
        }
    }
    return nfq_set_verdict(qh, id, NF_ACCEPT, 0, NULL);
}

int main(int argc, char **argv) {
    struct nfq_handle *h;
    struct nfq_q_handle *qh;
    int fd;
    int rv;
    char buf[4096] __attribute__ ((aligned));

    printf("--- DPI Evasion Motoru (C) - TAM SÜRÜM (Mühürleme Aktif) ---\n");

    raw_sock = socket(AF_INET, SOCK_RAW, IPPROTO_RAW);
    if (raw_sock < 0) {
        fprintf(stderr, "[!] HATA: Raw Socket açılamadı.\n");
        exit(1);
    }

    // YENİ VE ÇOK KRİTİK İZİN: Linux'a "IP Başlıklarını ben yazacağım, sen karışma" diyoruz.
    int one = 1;
    if (setsockopt(raw_sock, IPPROTO_IP, IP_HDRINCL, &one, sizeof(one)) < 0) {
        fprintf(stderr, "[!] HATA: IP_HDRINCL izni alınamadı.\n");
        exit(1);
    }

    h = nfq_open();
    if (!h) {
        fprintf(stderr, "HATA: nfq_open() başarısız!\n");
        exit(1);
    }
    nfq_bind_pf(h, AF_INET);
    qh = nfq_create_queue(h, 0, &cb, NULL);
    if (!qh) {
        fprintf(stderr, "HATA: Bekleme odası oluşturulamadı!\n");
        exit(1);
    }
    nfq_set_mode(qh, NFQNL_COPY_PACKET, 0xffff);
    fd = nfq_fd(h);
    
    printf("[*] Sistem hazır. Sansür duvarı atlatılıyor... (Ctrl+C ile çıkın)\n\n");
    
    while ((rv = recv(fd, buf, sizeof(buf), 0)) && rv >= 0) {
        nfq_handle_packet(h, buf, rv);
    }

    printf("\n[*] Kapatılıyor...\n");
    nfq_destroy_queue(qh);
    nfq_close(h);
    close(raw_sock);
    return 0;
}