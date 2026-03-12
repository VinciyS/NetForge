import os
import sys
import subprocess
import time
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.prompt import Prompt
from rich.text import Text

# Rich kütüphanesinin ana konsol objesi
console = Console()

class NetForge:
    def __init__(self):
        self.version = "v1.0-CYBERPUNK"
        self.ttl_conf_path = "/etc/sysctl.d/99-ttl-bypass.conf"
        self.default_ttl = "64"
        self.bypass_ttl = "65"
        self.check_root()

    def check_root(self):
        """Uygulamanın root yetkisiyle çalışıp çalışmadığını kontrol eder."""
        if os.geteuid() != 0:
            console.print("\n[bold red][!] KRİTİK HATA:[/bold red] Çekirdek ayarlarını değiştirmek için [bold white]root (sudo)[/bold white] yetkisi gerekiyor.")
            console.print("[cyan]Lütfen uygulamayı şu şekilde çalıştırın:[/cyan] [bold yellow]sudo python3 net_forge.py[/bold yellow]\n")
            sys.exit(1)

    def run_command(self, command, silent=False):
        """Terminal komutlarını arka planda çalıştırır ve çıktısını döndürür."""
        try:
            result = subprocess.run(command, shell=True, capture_output=True, text=True, check=True)
            return result.stdout.strip()
        except subprocess.CalledProcessError:
            return None

    def clear_screen(self):
        os.system('clear' if os.name == 'posix' else 'cls')

    def show_header(self):
        self.clear_screen()
        title = Text("N E T F O R G E", style="bold cyan", justify="center")
        subtitle = Text("Ağ Manipülasyon ve Anti-Sansür Komuta Merkezi", style="magenta", justify="center")
        
        current_ttl = self.run_command("sysctl -n net.ipv4.ip_default_ttl", silent=True)
        status_text = f"Mevcut Sistem TTL: {current_ttl if current_ttl else 'Bilinmiyor'}"

        panel = Panel(
            Text.assemble(title, "\n", subtitle, "\n\n", Text(status_text, style="dim white", justify="center")),
            border_style="green",
            padding=(1, 2),
            title=f"[yellow]{self.version}[/yellow]",
            title_align="right"
        )
        console.print(panel)

    def show_menu(self):
        table = Table(show_header=False, box=None, padding=(0, 2))
        table.add_column("Tuş", style="bold green", justify="right")
        table.add_column("İşlem Modülü", style="cyan")

        table.add_row("[ 1 ]", "Geçici TTL Kalkanı [dim](Hotspot engelini bir kerelik aş)[/dim]")
        table.add_row("[ 2 ]", "Kalıcı TTL Kalkanı [dim](Ayarı sisteme kalıcı olarak yaz)[/dim]")
        table.add_row("[ 3 ]", "Ağ Doktoru [dim](Fiziksel bağlantı ve DNS teşhisi)[/dim]")
        table.add_row("[ 4 ]", "MTU Analizi [dim](Ağdaki anormallikleri çöz ve optimize et)[/dim]")
        table.add_row("[ 5 ]", "[bold red]Sistemi Temizle[/bold red] [dim](Tüm bypass ayarlarını fabrika çıkışına döndür)[/dim]")
        table.add_row("[ 6 ]", "[bold yellow]DPI İllüzyon Motoru[/bold yellow] [dim](Özel C Motorunu Başlat)[/dim]")
        table.add_row("", "")
        table.add_row("[ 0 ]", "Sistemden Çıkış")

        menu_panel = Panel(table, title="[bold white]ANA MENÜ[/bold white]", border_style="cyan", title_align="left")
        console.print(menu_panel)


    # --- ENTEGRE EDİLEN MODÜLLER ---

    def action_ttl_bypass(self, persistent=False):
        mode_text = "Kalıcı" if persistent else "Geçici"
        console.print(f"\n[bold green][*][/bold green] Operatör kısıtlaması aşılıyor... ({mode_text} Mod - TTL {self.bypass_ttl})")
        
        with console.status("[bold cyan]Çekirdek parametreleri yeniden yazılıyor...[/bold cyan]", spinner="bouncingBar"):
            time.sleep(1) # Animasyonun görünmesi için minik bir gecikme
            self.run_command(f"sysctl -w net.ipv4.ip_default_ttl={self.bypass_ttl}")
            self.run_command(f"sysctl -w net.ipv6.conf.all.hop_limit={self.bypass_ttl}")
            
            if persistent:
                conf_content = f"net.ipv4.ip_default_ttl={self.bypass_ttl}\nnet.ipv6.conf.all.hop_limit={self.bypass_ttl}\n"
                try:
                    with open(self.ttl_conf_path, 'w') as f:
                        f.write(conf_content)
                    self.run_command("sysctl --system", silent=True)
                except Exception as e:
                    console.print(f"[bold red][!] Dosya yazma hatası:[/bold red] {e}")
                    return

        console.print(f"[bold yellow][+][/bold yellow] {mode_text} bypass başarıyla uygulandı!")
        Prompt.ask("\n[dim]Devam etmek için Enter'a basın[/dim]")

    def action_diagnostics(self):
        console.print("\n[bold magenta]" + "="*40 + "[/bold magenta]")
        console.print("[bold white]  AĞ SAĞLIK TEŞHİSİ BAŞLIYOR...[/bold white]")
        console.print("[bold magenta]" + "="*40 + "[/bold magenta]")

        with console.status("[bold cyan]Fiziksel dünyayla iletişim test ediliyor (8.8.8.8)...[/bold cyan]", spinner="dots"):
            ping_ip = self.run_command("ping -c 2 -W 2 8.8.8.8", silent=True)
        
        if ping_ip:
            console.print("[bold green][+][/bold green] Fiziksel Bağlantı: [bold white]SAĞLIKLI[/bold white] (Paketler ulaşıyor)")
            
            with console.status("[bold cyan]DNS İsim Çözümleme test ediliyor (google.com)...[/bold cyan]", spinner="dots"):
                ping_dns = self.run_command("ping -c 2 -W 2 google.com", silent=True)
            
            if ping_dns:
                console.print("[bold green][+][/bold green] DNS Çözümleme: [bold white]SAĞLIKLI[/bold white] (Sistem isimleri anlıyor)")
                console.print("\n[bold cyan][SONUÇ][/bold cyan] Ağınız şu an tamamen sağlıklı çalışıyor.")
            else:
                console.print("[bold red][-][/bold red] DNS Çözümleme: [bold red]BAŞARISIZ[/bold red] (Sistem körleşmiş)")
                console.print("\n[bold yellow][TEŞHİS][/bold yellow] Fiziksel internet var ama DNS kilitlenmesi yaşıyorsunuz.")
        else:
            console.print("[bold red][-][/bold red] Fiziksel Bağlantı: [bold red]BAŞARISIZ[/bold red]")
            console.print("\n[bold yellow][TEŞHİS][/bold yellow] Ağın dış dünyayla fiziksel bağlantısı tamamen kopuk.")
        
        Prompt.ask("\n[dim]Devam etmek için Enter'a basın[/dim]")

    def action_mtu_fix(self):
        interface = self.run_command("ip route get 8.8.8.8 | awk 'NR==1 {print $5}'", silent=True)
        if not interface:
            console.print("\n[bold red][!][/bold red] Aktif ağ bağlantısı bulunamadı!")
            Prompt.ask("\n[dim]Devam etmek için Enter'a basın[/dim]")
            return

        console.print(f"\n[bold green][*][/bold green] Analiz edilen ağ arabirimi: [bold white]{interface}[/bold white]")
        test_mtu_values = [1500, 1492, 1450, 1420, 1400, 1360, 1280]
        optimal_mtu = None

        with console.status("[bold cyan]Ağın travma (parçalanma) sınırları test ediliyor...[/bold cyan]", spinner="aesthetic"):
            for mtu in test_mtu_values:
                payload_size = mtu - 28
                test_command = f"ping -M do -s {payload_size} -c 1 -W 1 8.8.8.8"
                result = self.run_command(test_command, silent=True)
                
                if result:
                    optimal_mtu = mtu
                    break # En yüksek değeri bulduk
                time.sleep(0.3)

        if optimal_mtu:
            console.print(f"[bold yellow][+][/bold yellow] TEŞHİS: Güvenli sınır [bold white]MTU {optimal_mtu}[/bold white] olarak belirlendi.")
            with console.status(f"[bold cyan]MTU {optimal_mtu} sisteme işleniyor...[/bold cyan]"):
                self.run_command(f"ip link set dev {interface} mtu {optimal_mtu}", silent=True)
            console.print("[bold green][+][/bold green] Tedavi uygulandı. Ağ tıkanıklıkları çözülmüş olmalı.")
        else:
            console.print("\n[bold red][!][/bold red] Sistem 1280 MTU'yu bile reddediyor. Ciddi bir anomali var.")
            
        Prompt.ask("\n[dim]Devam etmek için Enter'a basın[/dim]")

    def action_revert(self):
        console.print("\n[bold green][*][/bold green] Sistem orijinal ayarlarına (Fabrika Çıkışı) döndürülüyor...")
        with console.status("[bold cyan]Kurallar temizleniyor...[/bold cyan]", spinner="bouncingBar"):
            if os.path.exists(self.ttl_conf_path):
                os.remove(self.ttl_conf_path)
            self.run_command(f"sysctl -w net.ipv4.ip_default_ttl={self.default_ttl}")
            self.run_command(f"sysctl -w net.ipv6.conf.all.hop_limit={self.default_ttl}")
            self.run_command("sysctl --system", silent=True)
            time.sleep(1)
            
        console.print(f"[bold yellow][+][/bold yellow] Sistem varsayılan ayarlara (TTL {self.default_ttl}) başarıyla geri döndü.")
        Prompt.ask("\n[dim]Devam etmek için Enter'a basın[/dim]")

    def action_DPI_Engine(self):
        engine_path = "./DPI_Engine"
        
        # 1. Kontrol: C motoru derlenmiş mi?
        if not os.path.exists(engine_path):
            console.print("\n[bold red][!] KRİTİK EKSİK:[/bold red] DPI_Engine çalıştırılabilir dosyası bulunamadı.")
            console.print("[dim]Lütfen önce aynı klasörde terminali açıp şu komutla motoru derleyin:[/dim]")
            console.print("[bold yellow]gcc DPI_Engine.c -o DPI_Engine -lnetfilter_queue[/bold yellow]")
            Prompt.ask("\n[dim]Ana menüye dönmek için Enter'a basın[/dim]")
            return

        console.print("\n[bold green][*][/bold green] DPI İllüzyon Motoru (C Çekirdeği) ayağa kaldırılıyor...")
        
        # 2. Tuzağı Kur (İnterneti NFQUEUE'ya Yönlendir)
        with console.status("[bold cyan]Sistem ağacına kanca atılıyor (iptables -> NFQUEUE 0)...[/bold cyan]"):
            self.run_command("iptables -A OUTPUT -p tcp --dport 443 -j NFQUEUE --queue-num 0", silent=True)
            time.sleep(1)

        console.print("[bold yellow][!] İNTERNET TRAFİĞİ BAŞARIYLA KESİLDİ VE MOTORA YÖNLENDİRİLDİ.[/bold yellow]")
        console.print("[dim]Logları canlı izliyorsunuz. Çıkmak ve interneti düzeltmek için Ctrl+C'ye basın.[/dim]\n")
        console.print("[bold magenta]" + "-"*50 + "[/bold magenta]")

        # 3. Motoru Çalıştır ve Çıktıları Yönet
        try:
            # C programını başlatıyoruz. Çıktıları (stdout) doğrudan bu terminale akacak.
            process = subprocess.Popen([engine_path])
            process.wait() # Kullanıcı Ctrl+C yapana kadar bekle
            
        except KeyboardInterrupt:
            # Kullanıcı Ctrl+C yaptığı an motoru nazikçe durdur
            process.terminate()
            console.print("\n\n[bold yellow][*] Motor durduruldu. Operasyon iptal ediliyor...[/bold yellow]")
            
        finally:
            # 4. TEMİZLİK (Cankurtaran Halatı)
            # Ne olursa olsun, program çökse bile iptables tuzağını siliyoruz ki internet geri gelsin!
            console.print("[bold magenta]" + "-"*50 + "[/bold magenta]")
            with console.status("[bold cyan]Kancalar sökülüyor, ağ trafiği normale döndürülüyor...[/bold cyan]"):
                self.run_command("iptables -D OUTPUT -p tcp --dport 443 -j NFQUEUE --queue-num 0", silent=True)
                time.sleep(1.5)
            
            console.print("[bold green][+][/bold green] Ağ iyileştirildi ve serbest bırakıldı. Ana menüye dönülüyor.")
            time.sleep(1)

    # --- ANA DÖNGÜ ---
    def run(self):
        while True:
            self.show_header()
            self.show_menu()
            
            choice = Prompt.ask("\n[bold magenta]>[/bold magenta] Komut Girin", choices=["0", "1", "2", "3", "4", "5", "6"])

            if choice == "0":
                console.print("\n[bold cyan]Bağlantı kesiliyor... Kendine iyi bak, siber dünyada güvende kal.[/bold cyan]\n")
                sys.exit(0)
            elif choice == "1":
                self.action_ttl_bypass(persistent=False)
            elif choice == "2":
                self.action_ttl_bypass(persistent=True)
            elif choice == "3":
                self.action_diagnostics()
            elif choice == "4":
                self.action_mtu_fix()
            elif choice == "5":
                self.action_revert()
            elif choice == "6":
                self.action_DPI_Engine()


if __name__ == "__main__":
    try:
        app = NetForge()
        app.run()
    except KeyboardInterrupt:
        console.print("\n[bold red]İşlem kullanıcı tarafından iptal edildi. Çıkılıyor...[/bold red]")
        sys.exit(0)