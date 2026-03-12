import os
import sys
import subprocess
import time
import shutil
import signal
import tempfile
import json
import threading
from pathlib import Path
from collections import defaultdict, deque

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.prompt import Prompt
from rich.text import Text
from rich.layout import Layout
from rich.live import Live
from rich.columns import Columns
from rich.rule import Rule
from rich.align import Align

from NetMedic import NetMedic 

try:
    import psutil
    PSUTIL_AVAILABLE = True
except ImportError:
    PSUTIL_AVAILABLE = False

console = Console()


class NetForge:

    VERSION = "v1.2-CYBERPUNK"
    TTL_CONF_PATH = Path("/etc/sysctl.d/99-ttl-bypass.conf")

    DEFAULT_TTL = 64
    # Allow override via environment variable for flexibility
    BYPASS_TTL = int(os.environ.get("NETFORGE_TTL", 65))

    TEST_IP = "8.8.8.8"

    def __init__(self):
        self.check_root()
        self._log: deque = deque(maxlen=10) # Aksiyon çıktılarını tutan log tamponu — layout'ta gösterilir
        self.dpi_process = None  #Arka planda çalışan motorun referansını tutacak

    # ------------------------------------------------
    # SYSTEM UTILITIES
    # ------------------------------------------------

    def check_root(self):
        if os.geteuid() != 0:
            console.print("\n[bold red]Root yetkisi gerekli.[/bold red]")
            console.print("Çalıştırma:\n[bold yellow]sudo python3 net_forge.py[/bold yellow]\n")
            sys.exit(1)

    def run_command(self, cmd, timeout=10):
        """
        Güvenli subprocess wrapper — tüm olası hatalar yakalanır.
        Returns: (returncode, stdout, stderr)
        """
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout
            )
            return result.returncode, result.stdout.strip(), result.stderr.strip()

        except subprocess.TimeoutExpired:
            return -1, "", f"Timeout: '{' '.join(cmd)}' komutu zaman aşımına uğradı"

        except FileNotFoundError:
            return -1, "", f"Komut bulunamadı: '{cmd[0]}'"

        except PermissionError:
            return -1, "", f"Erişim reddedildi: '{cmd[0]}'"

        except Exception as e:
            return -1, "", f"Beklenmeyen hata: {e}"

    def clear_screen(self):
        # Rich'in dahili clear metodu — subprocess overhead'inden kaçınır
        console.clear()

    def command_exists(self, cmd):
        return shutil.which(cmd) is not None

    def require_command(self, cmd) -> bool:
        """
        Komutun varlığını kontrol eder, yoksa kullanıcıyı bilgilendirir.
        Returns: True if exists, False otherwise
        """
        if not self.command_exists(cmd):
            self._log.append(f"[red]'{cmd}' komutu sistemde bulunamadı.[/red]")
            return False
        return True

    # ------------------------------------------------
    # UI
    # ------------------------------------------------

    def show_header(self):
        """Geriye dönük uyumluluk — doğrudan print eder."""
        console.print(self.build_header())

    def build_header(self, ttl: str = "") -> Panel:
        """Header panelini renderable olarak döndürür."""
        if not ttl:
            rc, ttl_val, _ = self.run_command(["sysctl", "-n", "net.ipv4.ip_default_ttl"])
            ttl = ttl_val if rc == 0 else "?"

        title    = Text("N E T F O R G E", style="bold cyan", justify="center")
        subtitle = Text("Ağ Manipülasyon Merkezi", style="magenta", justify="center")
        status   = Text(f"TTL: {ttl}", style="dim white", justify="center")

        return Panel(
            Text.assemble(title, "\n", subtitle, "\n\n", status),
            border_style="green",
            padding=(0, 2),
            title=f"[yellow]{self.VERSION}[/yellow]"
        )

    def show_menu(self):
        """Geriye dönük uyumluluk — doğrudan print eder."""
        console.print(self.build_menu())

    def build_menu(self) -> Panel:
        """Menü panelini renderable olarak döndürür."""
        table = Table(show_header=False, box=None, padding=(0, 1))
        table.add_column("Tuş", style="bold green", justify="right", width=4)
        table.add_column("Modül", style="cyan")

        table.add_row("[1]", "Geçici TTL bypass")
        table.add_row("[2]", "Kalıcı TTL bypass")
        table.add_row("[3]", "Ağ diagnostik")
        table.add_row("[4]", "MTU analizi")
        table.add_row("[5]", "Sistemi temizle")
        table.add_row("[6]", "DPI Engine")
        table.add_row("[0]", "[red]Çıkış[/red]")

        return Panel(table, border_style="cyan", title="[dim]Modüller[/dim]", padding=(0, 0))

    # ------------------------------------------------
    # TTL BYPASS
    # ------------------------------------------------

    def write_atomic(self, path: Path, content: str):
        """
        Atomik dosya yazma — hata durumunda geçici dosya temizlenir.
        """
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                "w", delete=False, dir=path.parent
            ) as tmp:
                tmp.write(content)
                tmp_path = Path(tmp.name)
            os.replace(tmp_path, path)
        except Exception:
            if tmp_path and tmp_path.exists():
                tmp_path.unlink()
            raise

    def _apply_ttl(self, ttl_value: int) -> bool:
        """
        TTL'yi hem IPv4 hem IPv6 için uygular.
        Returns: True if both succeeded, False otherwise.
        """
        success = True

        # IPv4
        rc, _, err = self.run_command([
            "sysctl", f"net.ipv4.ip_default_ttl={ttl_value}"
        ])
        if rc != 0:
            console.print(f"[red]IPv4 TTL ayarlanamadı: {err}[/red]")
            success = False

        # IPv6 — bazı sistemlerde 'all', bazılarında 'default' çalışır
        rc, _, err = self.run_command([
            "sysctl", f"net.ipv6.conf.all.hop_limit={ttl_value}"
        ])
        if rc != 0:
            # Fallback: 'default' anahtarını dene
            rc2, _, err2 = self.run_command([
                "sysctl", f"net.ipv6.conf.default.hop_limit={ttl_value}"
            ])
            if rc2 != 0:
                console.print(
                    f"[yellow]IPv6 hop_limit ayarlanamadı (all: {err} / default: {err2})[/yellow]"
                )
                # IPv6 başarısızlığı kritik sayılmaz, devam et

        return success

    def action_ttl_bypass(self, persistent=False):
        mode = "Kalıcı" if persistent else "Geçici"
        self._log.append(f"[green]TTL bypass ({mode}) başlatılıyor — Hedef TTL: {self.BYPASS_TTL}[/green]")

        if not self._apply_ttl(self.BYPASS_TTL):
            self._log.append("[red]TTL bypass başarısız oldu.[/red]")
            return

        if persistent:
            content = (
                f"net.ipv4.ip_default_ttl={self.BYPASS_TTL}\n"
                f"net.ipv6.conf.all.hop_limit={self.BYPASS_TTL}\n"
            )
            try:
                self.write_atomic(self.TTL_CONF_PATH, content)
                rc, _, err = self.run_command(["sysctl", "--system"])
                if rc != 0:
                    self._log.append(f"[red]sysctl --system hatası: {err}[/red]")
                    return
            except Exception as e:
                self._log.append(f"[red]Config yazılamadı: {e}[/red]")
                return

        self._log.append("[bold yellow]TTL bypass başarıyla uygulandı.[/bold yellow]")
    
    # ------------------------------------------------
    # NETWORK DIAGNOSTICS
    # ------------------------------------------------

    def ping_test(self, host) -> bool:

        if not self.require_command("ping"):
            return False

        rc, _, _ = self.run_command(
            ["ping", "-c", "2", "-W", "2", host]
        )
        return rc == 0

    def action_diagnostics(self):
        self._log.append("[magenta]Ağ teşhisi başlatıldı... (Lütfen bekleyin)[/magenta]")

        if self.ping_test(self.TEST_IP):
            self._log.append("[green]✔ Dış dünya ile iletişim var (8.8.8.8)[/green]")
            if self.ping_test("google.com"):
                self._log.append("[green]✔ İsim çözümleme (DNS) çalışıyor[/green]")
            else:
                self._log.append("[red]✘ DNS kilitlenmesi tespit edildi[/red]")
        else:
            self._log.append("[red]✘ İnternet bağlantısı tamamen kopuk[/red]")
        
    # ------------------------------------------------
    # MTU
    # ------------------------------------------------

    def get_interface(self) -> str | None:
        """
        JSON çıktısıyla interface tespiti — metin ayrıştırmaya göre daha sağlam.
        """
        rc, out, _ = self.run_command(
            ["ip", "-j", "route", "get", self.TEST_IP]
        )

        if rc != 0 or not out:
            return None

        try:
            routes = json.loads(out)
            return routes[0].get("dev")
        except (json.JSONDecodeError, IndexError, KeyError):
            return None

    # ------------------------------------------------
    # MTU (Akıllı Binary Search PMTUD)
    # ------------------------------------------------

    def action_mtu_fix(self):
        if not self.require_command("ping"):
            return
        interface = self.get_interface()
        if not interface:
            self._log.append("[red]Aktif ağ arabirimi bulunamadı[/red]")
            return

        self._log.append(f"[cyan]PMTUD Analizi Başladı (Arabirim: {interface})[/cyan]")
        
        # Kesin sınırı bulmak için Binary Search
        low = 1200
        high = 1500
        optimal = None

        while low <= high:
            mid = (low + high) // 2
            payload = mid - 28
            self._log.append(f"[dim]İkili Arama: {low}-{high} | Test: MTU {mid}[/dim]")

            rc, _, _ = self.run_command(["ping", "-M", "do", "-s", str(payload), "-c", "1", "-W", "1", self.TEST_IP])

            if rc == 0:
                optimal = mid
                low = mid + 1
            else:
                high = mid - 1
            time.sleep(0.1)

        if optimal:
            self._log.append(f"[bold green]Kusursuz MTU Bulundu: {optimal}[/bold green]")
            rc, _, err = self.run_command(["ip", "link", "set", "dev", interface, "mtu", str(optimal)])
            if rc != 0:
                self._log.append(f"[red]MTU ayarlanamadı: {err}[/red]")
            else:
                self._log.append("[bold yellow]Yeni MTU sisteme işlendi (Geçici)[/bold yellow]")
        else:
            self._log.append("[red]Hiçbir MTU değeri testi geçemedi![/red]")
    
    # ------------------------------------------------
    # REVERT
    # ------------------------------------------------

    def action_revert(self):
        self._log.append("[green]Sistem orijinal ayarlara (Fabrika Çıkışı) döndürülüyor...[/green]")

        if self.TTL_CONF_PATH.exists():
            self.TTL_CONF_PATH.unlink()
            self._log.append(f"[dim]Kalıcı ayar dosyası (.conf) silindi.[/dim]")

        if not self._apply_ttl(self.DEFAULT_TTL):
            self._log.append("[red]TTL sıfırlanırken hata oluştu.[/red]")
            return

        rc, _, err = self.run_command(["sysctl", "--system"])
        if rc != 0:
            self._log.append(f"[red]sysctl hatası: {err}[/red]")

        self._log.append("[bold yellow]Tüm bypass kuralları temizlendi.[/bold yellow]")

    
    # ------------------------------------------------
    # Fıx My Internet
    # ------------------------------------------------

    def action_fix_internet(self):
        self._log.append("[bold red]ACİL DURUM PROTOKOLÜ BAŞLATILDI: Ağ Modülü Sıfırlanıyor![/bold red]")
        
        medic = NetMedic()
        # heal_network içindeki 'yield' mesajları geldikçe anında UI loglarımıza akacak
        for status_message in medic.heal_network():
            self._log.append(status_message)
            
        self._log.append("[bold yellow]Lütfen modemin size IP ataması için 3-5 saniye bekleyin.[/bold yellow]")
    
    # ------------------------------------------------
    # DPI ENGINE
    # ------------------------------------------------

    # iptables filter tablosu — NFQUEUE bypass (mark=1 paketler)
    BYPASS_MARK_RULE = [
        "iptables", "-I", "OUTPUT", "1",
        "-p", "tcp", "--dport", "443",
        "-m", "mark", "--mark", "0x1",
        "-j", "ACCEPT"
    ]
    BYPASS_MARK_RULE_DELETE = [
        "iptables", "-D", "OUTPUT",
        "-p", "tcp", "--dport", "443",
        "-m", "mark", "--mark", "0x1",
        "-j", "ACCEPT"
    ]

    # iptables raw tablosu — conntrack bypass (mark=1 paketler)
    # Kritik: NOTRACK olmadan kernel enjekte edilen paketi INVALID
    # olarak işaretleyip düşürüyor.
    NOTRACK_RULE = [
        "iptables", "-t", "raw", "-I", "OUTPUT", "1",
        "-p", "tcp", "--dport", "443",
        "-m", "mark", "--mark", "0x1",
        "-j", "NOTRACK"
    ]
    NOTRACK_RULE_DELETE = [
        "iptables", "-t", "raw", "-D", "OUTPUT",
        "-p", "tcp", "--dport", "443",
        "-m", "mark", "--mark", "0x1",
        "-j", "NOTRACK"
    ]

    NFQUEUE_RULE = [
        "iptables", "-A", "OUTPUT",
        "-p", "tcp", "--dport", "443",
        "-j", "NFQUEUE", "--queue-num", "0"
    ]
    NFQUEUE_RULE_DELETE = [
        "iptables", "-D", "OUTPUT",
        "-p", "tcp", "--dport", "443",
        "-j", "NFQUEUE", "--queue-num", "0"
    ]

    def _cleanup_rules(self):
        """
        Önceki çalıştırmadan kalma iptables kurallarını ve
        conntrack durumunu temizler. DPI başlamadan önce
        ve kapanırken çağrılır.
        """
        # Varsa önceki kuralları sil (hata önemsiz — yoksa zaten geçer)
        self.run_command(self.NFQUEUE_RULE_DELETE)
        self.run_command(self.BYPASS_MARK_RULE_DELETE)
        self.run_command(self.NOTRACK_RULE_DELETE)

        # Conntrack tablosunu sıfırla — önceki bozuk bağlantı durumlarını temizler
        if self.command_exists("conntrack"):
            self.run_command(["conntrack", "-F"])

    def action_dpi_engine(self):

        if not self.require_command("iptables"):
            return

        engine = Path(__file__).parent / "DPI_Engine"

        if not engine.exists():
            self._log.append("[red]DPI Engine bulunamadı! Önce gcc ile derleyin.[/red]")
            return

        # 1. DURUM: MOTOR ZATEN ÇALIŞIYORSA -> DURDUR VE TEMİZLE
        if self.dpi_process is not None and self.dpi_process.poll() is None:
            self._log.append("[yellow]DPI Motoru durduruluyor...[/yellow]")
            try:
                # Motoru ve alt işlemlerini güvenlice sonlandır
                os.killpg(os.getpgid(self.dpi_process.pid), signal.SIGTERM)
            except Exception:
                pass
            
            self._cleanup_rules()
            self.dpi_process = None
            self._log.append("[bold green]Ağ trafiği normale döndü. Motor Kapalı.[/bold green]")
            return

        # 2. DURUM: MOTOR ÇALIŞMIYORSA -> AĞI KES VE ARKA PLANDA BAŞLAT
        self._log.append("[dim]Önceki kalıntı kurallar temizleniyor...[/dim]")
        self._cleanup_rules()

        # İptables Kurallarını Kur
        for rule, name in [
            (self.NOTRACK_RULE, "NOTRACK"),
            (self.BYPASS_MARK_RULE, "Bypass Mark"),
            (self.NFQUEUE_RULE, "NFQUEUE")
        ]:
            rc, _, err = self.run_command(rule)
            if rc != 0:
                self._log.append(f"[red]{name} kuralı kurulamadı: {err}[/red]")
                self._cleanup_rules()
                return

        self._log.append("[yellow]Trafik NFQUEUE'ya bağlandı. Motor Ateşleniyor![/yellow]")

        try:
            # Motoru Terminale Basmak Yerine, stdout=PIPE ile görünmez bir boruya alıyoruz
            self.dpi_process = subprocess.Popen(
                [str(engine)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1, # Satır satır anında oku
                preexec_fn=os.setsid
            )

            # Borudaki veriyi sürekli okuyup Arayüze basacak olan Arka Plan İşçisi (Thread)
            def log_reader():
                # Borudan satır satır log bekle
                for line in iter(self.dpi_process.stdout.readline, ''):
                    if line:
                        clean = line.strip()
                        # Gelen logu siberpunk tarzıyla UI listesine ekle
                        self._log.append(f"[bold magenta]\[DPI][/bold magenta] [white]{clean}[/white]")

            # İşçiyi başlat ve serbest bırak (UI'ı dondurmaması için daemon=True)
            t = threading.Thread(target=log_reader, daemon=True)
            t.start()

        except Exception as e:
            self._log.append(f"[red]DPI Engine başlatılamadı: {e}[/red]")
            self._cleanup_rules()
            self.dpi_process = None

    # ------------------------------------------------
    # LIVE NETWORK MONITOR
    # ------------------------------------------------

    def action_live_monitor(self):

        if not PSUTIL_AVAILABLE:
            console.print("[red]psutil kurulu değil.[/red]")
            console.print("Kurmak için: [bold]pip install psutil --break-system-packages[/bold]")
            Prompt.ask("\nDevam için Enter")
            return

        # ---- Yardımcı fonksiyonlar ----

        def fmt_speed(bps: float) -> str:
            """Byte/s → okunabilir string"""
            if bps >= 1_048_576:
                return f"{bps / 1_048_576:6.1f} MB/s"
            elif bps >= 1024:
                return f"{bps / 1024:6.1f} KB/s"
            else:
                return f"{bps:6.0f}  B/s"

        def fmt_bytes(b: int) -> str:
            if b >= 1_073_741_824:
                return f"{b / 1_073_741_824:.2f} GB"
            elif b >= 1_048_576:
                return f"{b / 1_048_576:.2f} MB"
            elif b >= 1024:
                return f"{b / 1024:.2f} KB"
            return f"{b} B"

        def speed_bar(bps: float, max_bps: float = 10_485_760, width: int = 16) -> str:
            """Hız için ASCII bar (max 10 MB/s baz alınır)"""
            ratio = min(bps / max_bps, 1.0) if max_bps > 0 else 0
            filled = int(ratio * width)
            bar = "█" * filled + "░" * (width - filled)
            return bar

        def get_process_connections() -> list:
            """
            Aktif bağlantıları process'e göre gruplar.
            Her process için (isim, tcp_count, udp_count) döner.
            Root olmadan bazı PID'lere erişilemeyebilir — hata görmezden gelinir.
            """
            pid_tcp = defaultdict(int)
            pid_udp = defaultdict(int)

            try:
                for conn in psutil.net_connections(kind='inet'):
                    if conn.pid is None:
                        continue
                    if conn.status in ('ESTABLISHED', 'SYN_SENT', ''):
                        import socket
                        if conn.type == socket.SOCK_STREAM:
                            pid_tcp[conn.pid] += 1
                        else:
                            pid_udp[conn.pid] += 1
            except (psutil.AccessDenied, PermissionError):
                pass

            all_pids = set(pid_tcp.keys()) | set(pid_udp.keys())
            result = []
            for pid in all_pids:
                try:
                    name = psutil.Process(pid).name()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    name = f"pid:{pid}"
                result.append((name, pid_tcp[pid], pid_udp[pid]))

            # TCP bağlantı sayısına göre sırala
            result.sort(key=lambda x: x[1] + x[2], reverse=True)
            return result[:8]

        def build_layout(
            dl: float, ul: float,
            total_dl: int, total_ul: int,
            tcp_count: int, udp_count: int,
            processes: list,
            iface: str,
            tick: int,
        ) -> Layout:

            layout = Layout()
            layout.split_column(
                Layout(name="header", size=3),
                Layout(name="body"),
                Layout(name="footer", size=1),
            )
            layout["body"].split_row(
                Layout(name="left"),
                Layout(name="right"),
            )

            # ── HEADER ──
            blink = "[bold green]●[/bold green]" if tick % 2 == 0 else "[green]○[/green]"
            header_text = Text.assemble(
                ("  NETFORGE ", "bold cyan"),
                ("// ", "dim white"),
                ("LIVE NETWORK MONITOR  ", "bold white"),
                (f"  {blink} CANLI  ", ""),
                (f"  iface: {iface}", "dim cyan"),
            )
            layout["header"].update(
                Panel(Align.center(header_text), style="bold green", padding=(0, 1))
            )

            # ── SOL PANEL: Hız + Bağlantı ──
            speed_table = Table(box=None, show_header=False, padding=(0, 1))
            speed_table.add_column(style="dim cyan", justify="right", width=12)
            speed_table.add_column(style="bold white", width=18)
            speed_table.add_column(style="dim white", width=18)

            dl_color = "bold green" if dl > 524_288 else "green"
            ul_color = "bold yellow" if ul > 524_288 else "yellow"

            speed_table.add_row(
                "▼ Download",
                f"[{dl_color}]{fmt_speed(dl)}[/{dl_color}]",
                f"[dim]{speed_bar(dl)}[/dim]"
            )
            speed_table.add_row(
                "▲ Upload",
                f"[{ul_color}]{fmt_speed(ul)}[/{ul_color}]",
                f"[dim]{speed_bar(ul)}[/dim]"
            )
            speed_table.add_row("", "", "")
            speed_table.add_row(
                "Toplam ▼",
                f"[dim green]{fmt_bytes(total_dl)}[/dim green]", ""
            )
            speed_table.add_row(
                "Toplam ▲",
                f"[dim yellow]{fmt_bytes(total_ul)}[/dim yellow]", ""
            )
            speed_table.add_row("", "", "")

            total_conn = tcp_count + udp_count
            speed_table.add_row(
                "Bağlantılar",
                f"[bold white]{total_conn}[/bold white]", ""
            )
            speed_table.add_row(
                "TCP",
                f"[cyan]{tcp_count}[/cyan]", ""
            )
            speed_table.add_row(
                "UDP",
                f"[magenta]{udp_count}[/magenta]", ""
            )

            layout["left"].update(
                Panel(speed_table, title="[bold cyan]● Hız & Bağlantı[/bold cyan]",
                      border_style="cyan", padding=(1, 2))
            )

            # ── SAĞ PANEL: Process tablosu ──
            proc_table = Table(
                show_header=True,
                header_style="bold cyan",
                box=None,
                padding=(0, 1),
                expand=True,
            )
            proc_table.add_column("Process", style="white", ratio=4)
            proc_table.add_column("TCP", style="cyan", justify="right", ratio=1)
            proc_table.add_column("UDP", style="magenta", justify="right", ratio=1)
            proc_table.add_column("Toplam", style="bold white", justify="right", ratio=1)

            if processes:
                max_conn = max((p[1] + p[2]) for p in processes) or 1
                for name, tcp, udp in processes:
                    total = tcp + udp
                    bar_len = int((total / max_conn) * 8)
                    bar = "[green]" + "▮" * bar_len + "[/green]" + "[dim]" + "▯" * (8 - bar_len) + "[/dim]"
                    proc_table.add_row(
                        f"{bar} [white]{name[:18]}[/white]",
                        str(tcp) if tcp else "[dim]0[/dim]",
                        str(udp) if udp else "[dim]0[/dim]",
                        f"[bold]{total}[/bold]",
                    )
            else:
                proc_table.add_row("[dim]Bağlantı yok[/dim]", "", "", "")

            layout["right"].update(
                Panel(proc_table, title="[bold cyan]● Aktif Processler[/bold cyan]",
                      border_style="cyan", padding=(1, 1))
            )

            # ── FOOTER ──
            layout["footer"].update(
                Align.center(
                    Text("  Çıkmak için Ctrl+C  ", style="dim white")
                )
            )

            return layout

        # ── Ana monitör döngüsü ──

        # Başlangıç snapshot'u al
        prev = psutil.net_io_counters()
        iface = self.get_interface() or "?"

        console.print(
            f"\n[green]Canlı monitör başlatılıyor[/green] "
            f"[dim](interface: {iface})[/dim]"
        )
        time.sleep(0.2)

        tick = 0
        refresh_rate = 1.0  # saniye

        try:
            with Live(
                console=console,
                refresh_per_second=2,
                screen=True,
            ) as live:
                while True:
                    time.sleep(refresh_rate)
                    tick += 1

                    curr = psutil.net_io_counters()
                    dl = (curr.bytes_recv - prev.bytes_recv) / refresh_rate
                    ul = (curr.bytes_sent - prev.bytes_sent) / refresh_rate
                    prev = curr

                    # Bağlantı sayıları
                    try:
                        import socket
                        all_conns = psutil.net_connections(kind='inet')
                        tcp_count = sum(
                            1 for c in all_conns
                            if c.type == socket.SOCK_STREAM
                            and c.status == 'ESTABLISHED'
                        )
                        udp_count = sum(
                            1 for c in all_conns
                            if c.type == socket.SOCK_DGRAM
                        )
                    except Exception:
                        tcp_count = udp_count = 0

                    processes = get_process_connections()

                    layout = build_layout(
                        dl=max(dl, 0),
                        ul=max(ul, 0),
                        total_dl=curr.bytes_recv,
                        total_ul=curr.bytes_sent,
                        tcp_count=tcp_count,
                        udp_count=udp_count,
                        processes=processes,
                        iface=iface,
                        tick=tick,
                    )
                    live.update(layout)

        except KeyboardInterrupt:
            pass

        console.print("\n[cyan]Monitör kapatıldı.[/cyan]")
        Prompt.ask("\nDevam için Enter")

    # ------------------------------------------------
    # ANA EKRAN — Ultra-Kompakt Tümleşik Layout
    # ------------------------------------------------

    def _build_main_screen(self, stats: dict, tick: int) -> Layout:

        def fmt_speed(bps):
            if bps >= 1_048_576: return f"{bps/1_048_576:5.1f} MB/s"
            if bps >= 1024:      return f"{bps/1024:5.1f} KB/s"
            return f"{bps:5.0f} B/s"

        def fmt_bytes(b):
            if b >= 1_073_741_824: return f"{b/1_073_741_824:.2f} GB"
            if b >= 1_048_576:     return f"{b/1_048_576:.2f} MB"
            if b >= 1024:          return f"{b/1024:.2f} KB"
            return f"{b} B"

        def speed_bar(bps, max_bps=10_485_760, width=10):
            ratio = min(bps / max_bps, 1.0) if max_bps > 0 else 0
            filled = int(ratio * width)
            return "█" * filled + "░" * (width - filled)

        blink = "[bold green]●[/bold green]" if tick % 2 == 0 else "[dim green]○[/dim green]"
        ttl   = stats.get("ttl", "?")
        iface = stats.get("iface", "?")
        dl    = stats.get("dl", 0.0)
        ul    = stats.get("ul", 0.0)
        tdl   = stats.get("total_dl", 0)
        tul   = stats.get("total_ul", 0)
        tcp   = stats.get("tcp", 0)
        udp   = stats.get("udp", 0)
        procs = stats.get("procs", [])

        # 1. KUSURSUZ LAYOUT AĞACI (Minimum Yükseklik Garantili)
        layout = Layout()
        layout.split_column(
            Layout(name="header", size=3),   # Sabit 3 satır
            Layout(name="body", ratio=1),    # Kalan boşluğu esnek kapla
            Layout(name="hint", size=1),     # Sabit 1 satır
        )
        layout["body"].split_row(
            Layout(name="left", ratio=1),
            Layout(name="right", ratio=1),
        )
        layout["left"].split_column(
            Layout(name="mon_left", ratio=1),
            Layout(name="menu", size=6),     # Sabit 6 satır (Çift sütun menü sayesinde)
        )
        layout["right"].split_column(
            Layout(name="mon_right", ratio=1),
            Layout(name="log", size=6),      # Menüyle aynı hizada sabit 6 satır
        )

        # ── HEADER ──
        header_text = Text.assemble(
            ("N E T F O R G E ", "bold cyan"),
            ("// Ağ Manipülasyon Merkezi // ", "dim white"),
            (f"TTL: {ttl} | Iface: {iface} | ", "cyan"),
            (f"{blink} CANLI", "")
        )
        layout["header"].update(Panel(Align.center(header_text), border_style="green", padding=(0,0)))

        # ── MONITOR SOL (Hızlar) ──
        dl_col = "bold green"  if dl > 524_288 else "green"
        ul_col = "bold yellow" if ul > 524_288 else "yellow"
        
        st = Table(box=None, show_header=False, padding=(0, 1), expand=True)
        st.add_column(ratio=1); st.add_column(ratio=1)
        st.add_row(f"▼ DL: [{dl_col}]{fmt_speed(dl)}[/{dl_col}]", f"▲ UL: [{ul_col}]{fmt_speed(ul)}[/{ul_col}]")
        st.add_row(f"[dim green]{speed_bar(dl)}[/dim green]", f"[dim yellow]{speed_bar(ul)}[/dim yellow]")
        st.add_row("", "")
        st.add_row(f"Toplam ▼: [cyan]{fmt_bytes(tdl)}[/cyan]", f"Toplam ▲: [cyan]{fmt_bytes(tul)}[/cyan]")
        st.add_row(f"TCP: [white]{tcp}[/white]", f"UDP: [white]{udp}[/white]")
        
        layout["mon_left"].update(Panel(st, title="[bold cyan]Hız Durumu[/bold cyan]", border_style="cyan", padding=(0,0)))

        # ── MONITOR SAĞ (Processler) ──
        pt = Table(box=None, show_header=False, padding=(0, 1), expand=True)
        pt.add_column(ratio=3, no_wrap=True, overflow="ellipsis")
        pt.add_column(ratio=1, justify="right")
        
        if procs:
            mx = max((p[1]+p[2]) for p in procs) or 1
            for name, ptcp, pudp in procs[:4]: # Yükseklik taşmasın diye maksimum 4 işlem
                tot = ptcp + pudp
                bl  = int((tot / mx) * 5)
                bar = "[green]" + "▮"*bl + "[/green][dim]" + "▯"*(5-bl) + "[/dim]"
                pt.add_row(f"{bar} [white]{name}[/white]", f"[cyan]{ptcp}[/cyan]|[magenta]{pudp}[/magenta]")
        else:
            pt.add_row("[dim]Toplanıyor...[/dim]", "")

        layout["mon_right"].update(Panel(pt, title="[bold cyan]Aktif İşlemler[/bold cyan]", border_style="cyan", padding=(0,0)))

        # Motorun çalışıp çalışmadığını kontrol et
        is_running = hasattr(self, 'dpi_process') and self.dpi_process and self.dpi_process.poll() is None
        dpi_status = "[bold green](ÇALIŞIYOR)[/bold green]" if is_running else "[dim](Kapalı)[/dim]"

        # ── KİTLESEL ÇÖZÜM: ÇİFT SÜTUN MENÜ ──
        # Menü dikeyde yer kaplamasın diye yan yana 2 sütun yaptık
        menu_table = Table(show_header=False, box=None, padding=(0, 1), expand=True)
        menu_table.add_column(style="bold green", justify="right")
        menu_table.add_column(style="cyan", no_wrap=True)
        menu_table.add_column(style="bold green", justify="right")
        menu_table.add_column(style="cyan", no_wrap=True)

        menu_table.add_row("[1]", "Geçici TTL", "[4]", "MTU Analizi")
        menu_table.add_row("[2]", "Kalıcı TTL", "[5]", "Sistemi Temizle")
        menu_table.add_row("[3]", "Ağ Teşhisi", "[6]", f"DPI Motoru{dpi_status}")
        menu_table.add_row("[0]", "[red]Çıkış[/red]", "[7]", "[bold red]İnternetimi Kurtar[/bold red]", "")

        layout["menu"].update(Panel(menu_table, title="[dim]Komuta Modülleri[/dim]", border_style="cyan", padding=(0,0)))

        # ── LOG PANELI ──
        log_table = Table(box=None, show_header=False, padding=(0, 1), expand=True)
        log_table.add_column(style="white", no_wrap=True, overflow="ellipsis")
        # Menü boyutuyla (size=6) eşleşmesi için maksimum 4 log satırı (2 satır da border = 6)
        for line in list(self._log)[-4:] or ["[dim]— henüz çıktı yok —[/dim]"]:
            log_table.add_row(line)

        layout["log"].update(Panel(log_table, title="[bold cyan]● Sistem Logları[/bold cyan]", border_style="cyan", padding=(0,0)))

        # ── HINT (Alt Komut Satırı) ──
        cmd_display = stats.get("pending_cmd", "")
        hint_text = (
            f"[bold green]>[/bold green] [white]{cmd_display}[/white]█"
            if cmd_display else
            "[dim]Komut gir [bold white][0-6][/bold white] + Enter[/dim]"
        )
        layout["hint"].update(Align.center(Text.from_markup(hint_text)))

        return layout

    # ------------------------------------------------
    # AĞ İSTATİSTİKLERİ TOPLAYICI (arka plan thread)
    # ------------------------------------------------

    def _start_stats_thread(self, stats: dict, stop_event: threading.Event):
        """
        Arka planda saniyede bir ağ istatistiklerini günceller.
        `stats` dict'i thread-safe olmayan ama GIL korumalı şekilde günceller.
        """
        import socket as _socket

        def collect():
            prev = psutil.net_io_counters() if PSUTIL_AVAILABLE else None

            # TTL ve iface sadece başlangıçta al (yavaş komutlar)
            rc, ttl_val, _ = self.run_command(["sysctl", "-n", "net.ipv4.ip_default_ttl"])
            stats["ttl"]   = ttl_val if rc == 0 else "?"
            stats["iface"] = self.get_interface() or "?"

            while not stop_event.is_set():
                time.sleep(1.0)

                if not PSUTIL_AVAILABLE:
                    continue

                curr = psutil.net_io_counters()
                if prev:
                    stats["dl"] = max(curr.bytes_recv - prev.bytes_recv, 0)
                    stats["ul"] = max(curr.bytes_sent - prev.bytes_sent, 0)
                stats["total_dl"] = curr.bytes_recv
                stats["total_ul"] = curr.bytes_sent
                prev = curr

                try:
                    conns = psutil.net_connections(kind="inet")
                    stats["tcp"] = sum(1 for c in conns
                                       if c.type == _socket.SOCK_STREAM
                                       and c.status == "ESTABLISHED")
                    stats["udp"] = sum(1 for c in conns
                                       if c.type == _socket.SOCK_DGRAM)

                    pid_tcp = {}
                    pid_udp = {}
                    for c in conns:
                        if c.pid is None: continue
                        if c.type == _socket.SOCK_STREAM:
                            pid_tcp[c.pid] = pid_tcp.get(c.pid, 0) + 1
                        else:
                            pid_udp[c.pid] = pid_udp.get(c.pid, 0) + 1

                    procs = []
                    for pid in set(pid_tcp) | set(pid_udp):
                        try:
                            name = psutil.Process(pid).name()
                        except Exception:
                            name = f"pid:{pid}"
                        procs.append((name, pid_tcp.get(pid, 0), pid_udp.get(pid, 0)))

                    procs.sort(key=lambda x: x[1]+x[2], reverse=True)
                    stats["procs"] = procs[:6]

                except Exception:
                    pass

        t = threading.Thread(target=collect, daemon=True)
        t.start()
        return t

    # ------------------------------------------------
    # LOG YAKALAYICI
    # ------------------------------------------------

    def _capture_action(self, action_fn):
        """
        Bir aksiyon fonksiyonunu çalıştırır, konsol çıktısını
        self._log deque'una kaydeder.

        Yöntem: global `console` nesnesinin print metodunu geçici
        olarak sardığımız bir wrapper ile intercept ederiz.
        Prompt.ask çağrıları için konsol normal çalışmaya devam eder
        (zaten Live durdurulmuş olacak, terminal görünür).
        """
        import io as _io
        from rich.console import Console as _RichConsole

        # Capture konsolu — sadece metin, markup'ı striple
        buf = _io.StringIO()
        cap = _RichConsole(file=buf, highlight=False, markup=True,
                           width=60, no_color=False)

        original_print = console.print

        def intercepted_print(*args, **kwargs):
            # Orijinal konsola yaz (terminal görünür)
            original_print(*args, **kwargs)
            # Aynı zamanda capture konsola yaz
            try:
                cap.print(*args, **kwargs)
            except Exception:
                pass

        # Monkey-patch
        console.print = intercepted_print
        try:
            action_fn()
        finally:
            # Her zaman geri yükle
            console.print = original_print

        # Capture edilen çıktıyı satırlara böl ve _log'a ekle
        output = buf.getvalue()
        for line in output.splitlines():
            stripped = line.strip()
            if stripped:
                # ANSI escape kodlarını temizle
                import re
                clean = re.sub(r"\x1b\[[0-9;]*m", "", stripped)
                if clean:
                    self._log.append(clean)

    # ------------------------------------------------
    # MAIN LOOP
    # ------------------------------------------------

    def run(self):

        stats: dict = {
            "dl": 0.0, "ul": 0.0,
            "total_dl": 0, "total_ul": 0,
            "tcp": 0, "udp": 0,
            "procs": [], "ttl": "?", "iface": "?",
            "pending_cmd": "",
        }

        stop_event = threading.Event()

        if PSUTIL_AVAILABLE:
            self._start_stats_thread(stats, stop_event)
        else:
            rc, ttl_val, _ = self.run_command(["sysctl", "-n", "net.ipv4.ip_default_ttl"])
            stats["ttl"]   = ttl_val if rc == 0 else "?"
            stats["iface"] = self.get_interface() or "?"

        VALID   = {"0","1","2","3","4","5","6","7"}
        tick    = 0
        
        # DİKKAT: auto_refresh=False yaptık. Ekranı artık arka plan değil, BİZ kontrol edeceğiz!
        live    = Live(console=console, screen=True, vertical_overflow="crop", auto_refresh=False)

        actions = {
            "1": lambda: self.action_ttl_bypass(False),
            "2": lambda: self.action_ttl_bypass(True),
            "3": self.action_diagnostics,
            "4": self.action_mtu_fix,
            "5": self.action_revert,
            "6": self.action_dpi_engine,
            "7": self.action_fix_internet,
        }

        try:
            live.start()

            while True:
                # ── GİRİŞ: Non-blocking ve OPOST-safe (Güvenli) Okuma ──
                import sys as _sys
                import tty as _tty
                import termios as _termios
                import select as _select

                fd = _sys.stdin.fileno()
                old = _termios.tcgetattr(fd)
                typed = ""
                raw = ""

                try:
                    # setraw YERİNE setcbreak! 
                    # Bu sayede tuşları anında okuruz ama Rich'in '\n' (kutu çizim) kuralları bozulmaz!
                    _tty.setcbreak(fd)
                    
                    while True:
                        tick += 1
                        stats["pending_cmd"] = typed
                        
                        # Ekranı manuel olarak biz güncelliyoruz
                        live.update(self._build_main_screen(stats, tick))
                        live.refresh()

                        # select ile 0.25 saniye bekle. Tuşa basılırsa hemen işle, basılmazsa döngüye devam (ekranı yenile).
                        # Bu sayede ekran yırtılması (> A hatası) tamamen yok olur!
                        if _select.select([_sys.stdin], [], [], 0.25)[0]:
                            ch = _sys.stdin.read(1)
                            
                            if ch in ("\r", "\n"):   # Enter tuşu
                                raw = typed.strip()
                                break
                            elif ch in ("\x7f", "\x08"):  # Backspace
                                typed = typed[:-1]
                            elif ch == "\x03":         # Ctrl+C
                                raise KeyboardInterrupt
                            elif ch.isprintable():
                                typed = ch  # Sadece basılan TEK rakamı ekranda tut (0-6)
                finally:
                    # Terminali her işlemden sonra güvenli haline geri döndür
                    _termios.tcsetattr(fd, _termios.TCSADRAIN, old)

                if raw == "0":
                    self._log.append("[cyan]Sistemden güvenli çıkış yapılıyor...[/cyan]")
                    stop_event.set()
                    live.stop()
                    sys.exit()

                if raw not in VALID:
                    self._log.append(f"[red]Geçersiz komut: '{raw}'[/red]")
                    continue

                # ── AKSİYON MODÜLÜNÜ BAŞLAT ──
                # İşlemi arka planda başlatıyoruz ki arayüz saat gibi akmaya devam etsin.
                self._log.append(f"[dim]─── [{raw}] modülü tetiklendi ───[/dim]")

                action_thread = threading.Thread(target=actions[raw], daemon=True)
                action_thread.start()

                '''self._log.append(f"[dim]─── [{raw}] modülü tetiklendi ───[/dim]")
                self._capture_action(actions[raw])
                self._log.append("[dim]─────────────────────────[/dim]")'''

                live.start()

        except KeyboardInterrupt:
            pass
        finally:
            stop_event.set()
            try:
                live.stop()
            except Exception:
                pass
            console.print("\n[red]NetForge Komuta Merkezi kapatıldı.[/red]")

if __name__ == "__main__":
    try:
        NetForge().run()
    except KeyboardInterrupt:
        console.print("\n[red]Program durduruldu[/red]")
        sys.exit()  