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

try:
    from NetMedic import NetMedic
    NETMEDIC_AVAILABLE = True
except ImportError:
    NETMEDIC_AVAILABLE = False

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
    BYPASS_TTL = int(os.environ.get("NETFORGE_TTL", 65))
    TEST_IP = "8.8.8.8"

    def __init__(self):
        self.check_root()
        self._log: deque = deque(maxlen=10)
        self.dpi_process = None

    def check_root(self):
        if os.geteuid() != 0:
            console.print("\n[bold red]Root yetkisi gerekli.[/bold red]")
            console.print("Çalıştırma:\n[bold yellow]sudo python3 net_forge.py[/bold yellow]\n")
            sys.exit(1)

    def run_command(self, cmd, timeout=10):
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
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
        console.clear()

    def command_exists(self, cmd):
        return shutil.which(cmd) is not None

    def require_command(self, cmd) -> bool:
        if not self.command_exists(cmd):
            self._log.append(f"[red]'{cmd}' komutu sistemde bulunamadı.[/red]")
            return False
        return True

    def show_header(self):
        console.print(self.build_header())

    def build_header(self, ttl: str = "") -> Panel:
        if not ttl:
            rc, ttl_val, _ = self.run_command(["sysctl", "-n", "net.ipv4.ip_default_ttl"])
            ttl = ttl_val if rc == 0 else "?"
        title    = Text("N E T F O R G E", style="bold cyan", justify="center")
        subtitle = Text("Ağ Manipülasyon Merkezi", style="magenta", justify="center")
        status   = Text(f"TTL: {ttl}", style="dim white", justify="center")
        return Panel(Text.assemble(title, "\n", subtitle, "\n\n", status),
                     border_style="green", padding=(0, 2), title=f"[yellow]{self.VERSION}[/yellow]")

    def show_menu(self):
        console.print(self.build_menu())

    def build_menu(self) -> Panel:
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

    def write_atomic(self, path: Path, content: str):
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile("w", delete=False, dir=path.parent) as tmp:
                tmp.write(content)
                tmp_path = Path(tmp.name)
            os.replace(tmp_path, path)
        except Exception:
            if tmp_path and tmp_path.exists():
                tmp_path.unlink()
            raise

    def _apply_ttl(self, ttl_value: int) -> bool:
        success = True
        rc, _, err = self.run_command(["sysctl", f"net.ipv4.ip_default_ttl={ttl_value}"])
        if rc != 0:
            self._log.append(f"[red]IPv4 TTL ayarlanamadı: {err}[/red]")
            success = False
        rc, _, err = self.run_command(["sysctl", f"net.ipv6.conf.all.hop_limit={ttl_value}"])
        if rc != 0:
            rc2, _, err2 = self.run_command(["sysctl", f"net.ipv6.conf.default.hop_limit={ttl_value}"])
            if rc2 != 0:
                self._log.append(f"[yellow]IPv6 hop_limit ayarlanamadı[/yellow]")
        return success

    def action_ttl_bypass(self, persistent=False):
        mode = "Kalıcı" if persistent else "Geçici"
        self._log.append(f"[green]TTL bypass ({mode}) — Hedef: {self.BYPASS_TTL}[/green]")
        if not self._apply_ttl(self.BYPASS_TTL):
            self._log.append("[red]TTL bypass başarısız.[/red]")
            return
        if persistent:
            content = f"net.ipv4.ip_default_ttl={self.BYPASS_TTL}\nnet.ipv6.conf.all.hop_limit={self.BYPASS_TTL}\n"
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

    def ping_test(self, host) -> bool:
        if not self.require_command("ping"):
            return False
        rc, _, _ = self.run_command(["ping", "-c", "2", "-W", "2", host])
        return rc == 0

    def action_diagnostics(self):
        self._log.append("[magenta]Ağ teşhisi başlatıldı...[/magenta]")
        if self.ping_test(self.TEST_IP):
            self._log.append("[green]✔ İnternet bağlantısı var[/green]")
            if self.ping_test("google.com"):
                self._log.append("[green]✔ DNS çalışıyor[/green]")
            else:
                self._log.append("[red]✘ DNS kilitli![/red]")
        else:
            self._log.append("[red]✘ İnternet bağlantısı yok[/red]")

    def get_interface(self) -> str | None:
        rc, out, _ = self.run_command(["ip", "-j", "route", "get", self.TEST_IP])
        if rc != 0 or not out:
            return None
        try:
            return json.loads(out)[0].get("dev")
        except (json.JSONDecodeError, IndexError, KeyError):
            return None

    def action_mtu_fix(self):
        if not self.require_command("ping"):
            return
        interface = self.get_interface()
        if not interface:
            self._log.append("[red]Arabirim bulunamadı[/red]")
            return
        self._log.append(f"[cyan]PMTUD Analizi ({interface})[/cyan]")
        low, high, optimal = 1200, 1500, None
        while low <= high:
            mid = (low + high) // 2
            payload = mid - 28
            self._log.append(f"[dim]Test: MTU {mid}[/dim]")
            rc, _, _ = self.run_command(["ping", "-M", "do", "-s", str(payload), "-c", "1", "-W", "1", self.TEST_IP])
            if rc == 0:
                optimal = mid
                low = mid + 1
            else:
                high = mid - 1
            time.sleep(0.1)
        if optimal:
            self._log.append(f"[bold green]Optimal MTU: {optimal}[/bold green]")
            rc, _, err = self.run_command(["ip", "link", "set", "dev", interface, "mtu", str(optimal)])
            if rc != 0:
                self._log.append(f"[red]MTU ayarlanamadı: {err}[/red]")
            else:
                self._log.append("[yellow]MTU uygulandı (geçici)[/yellow]")
        else:
            self._log.append("[red]Uygun MTU bulunamadı[/red]")

    def action_revert(self):
        self._log.append("[green]Fabrika ayarlarına dönülüyor...[/green]")
        if self.TTL_CONF_PATH.exists():
            self.TTL_CONF_PATH.unlink()
        if not self._apply_ttl(self.DEFAULT_TTL):
            self._log.append("[red]TTL sıfırlanırken hata.[/red]")
            return
        rc, _, err = self.run_command(["sysctl", "--system"])
        if rc != 0:
            self._log.append(f"[red]sysctl hatası: {err}[/red]")
        self._log.append("[bold yellow]Tüm bypass kuralları temizlendi.[/bold yellow]")

    def action_fix_internet(self):
        if not NETMEDIC_AVAILABLE:
            self._log.append("[red]NetMedic modülü bulunamadı.[/red]")
            return
        self._log.append("[bold red]ACİL: Ağ Modülü Sıfırlanıyor![/bold red]")
        medic = NetMedic()
        for status_message in medic.heal_network():
            self._log.append(status_message)
        self._log.append("[yellow]Modemin IP ataması için 3-5 saniye bekleyin.[/yellow]")

    # ------------------------------------------------
    # POLICY ROUTING
    # ------------------------------------------------
    #
    # Mantık:
    #   Her interface için ayrı bir routing table (100, 101, 102...)
    #   oluşturulur. Sonra iptables ile belirli trafik (port/uygulama/
    #   protokol) o table'a yönlendirilir. Böylece:
    #     "oyun trafiği → eth0, indirme → wlan0" gibi kurallar çalışır.
    #
    # Linux routing table yapısı:
    #   /etc/iproute2/rt_tables dosyasında isim tanımlanır
    #   ip route add ... table <id>  ile tablo doldurulur
    #   ip rule add ... table <id>   ile kural eklenir
    # ------------------------------------------------

    PR_TABLE_BASE = 100          # İlk routing table ID'si
    PR_MARK_BASE  = 0x10         # İlk fwmark değeri (hex)
    PR_RT_TABLES  = Path("/etc/iproute2/rt_tables")

    def _pr_get_interfaces(self) -> list[dict]:
        """
        Sistemdeki aktif ağ arayüzlerini IP ve gateway bilgileriyle döner.
        Returns: [{"name": "eth0", "ip": "192.168.1.5", "gw": "192.168.1.1"}, ...]
        """
        rc, out, _ = self.run_command(["ip", "-j", "addr", "show"])
        if rc != 0 or not out:
            return []

        interfaces = []
        try:
            data = json.loads(out)
            for iface in data:
                name = iface.get("ifname", "")
                if name in ("lo",) or not iface.get("addr_info"):
                    continue
                # Sadece UP olan arayüzler
                if "UP" not in iface.get("flags", []):
                    continue
                for addr in iface["addr_info"]:
                    if addr.get("family") == "inet":
                        ip = addr.get("local", "")
                        # Gateway'i bul
                        rc2, gw_out, _ = self.run_command(
                            ["ip", "-j", "route", "show", "dev", name, "default"]
                        )
                        gw = ""
                        if rc2 == 0 and gw_out:
                            try:
                                routes = json.loads(gw_out)
                                gw = routes[0].get("gateway", "") if routes else ""
                            except Exception:
                                pass
                        interfaces.append({"name": name, "ip": ip, "gw": gw})
                        break
        except Exception:
            pass

        return interfaces

    def _pr_list_rules(self) -> list[dict]:
        """
        Mevcut NetForge policy routing kurallarını listeler.
        fwmark 0x10-0x1F arasındakileri NetForge kuralı sayar.
        """
        rc, out, _ = self.run_command(["ip", "-j", "rule", "show"])
        if rc != 0 or not out:
            return []
        rules = []
        try:
            data = json.loads(out)
            for rule in data:
                mark = rule.get("fwmark", "")
                if mark and mark.startswith("0x1") and len(mark) <= 4:
                    rules.append({
                        "priority": rule.get("priority", "?"),
                        "mark":     mark,
                        "table":    rule.get("table", "?"),
                    })
        except Exception:
            pass
        return rules

    def _pr_setup_table(self, iface: str, table_id: int, gateway: str) -> bool:
        """
        Verilen interface için routing table kurar.
        """
        # rt_tables dosyasına kaydet (idempotent)
        table_name = f"netforge_{iface}"
        try:
            current = self.PR_RT_TABLES.read_text()
            if table_name not in current:
                with open(self.PR_RT_TABLES, "a") as f:
                    f.write(f"{table_id}\t{table_name}\n")
        except Exception as e:
            self._log.append(f"[yellow]rt_tables yazılamadı (önemli değil): {e}[/yellow]")

        # Önce tabloyu temizle
        self.run_command(["ip", "route", "flush", "table", str(table_id)])

        if not gateway:
            self._log.append(f"[red]{iface} için gateway bulunamadı[/red]")
            return False

        # Default route ekle
        rc, _, err = self.run_command([
            "ip", "route", "add", "default",
            "via", gateway, "dev", iface,
            "table", str(table_id)
        ])
        if rc != 0:
            self._log.append(f"[red]Route eklenemedi ({iface}): {err}[/red]")
            return False

        return True

    def _pr_add_rule(self, mark: int, table_id: int) -> bool:
        """fwmark'a göre routing rule ekler."""
        rc, _, err = self.run_command([
            "ip", "rule", "add",
            "fwmark", hex(mark),
            "table", str(table_id),
            "priority", str(100 + table_id)
        ])
        if rc != 0 and "File exists" not in err:
            self._log.append(f"[red]Rule eklenemedi: {err}[/red]")
            return False
        return True

    def _pr_mark_traffic(self, mark: int, match_type: str, match_value: str) -> bool:
        """
        Belirli trafiği fwmark ile işaretler.
        match_type: "port", "proto", "uid"
        """
        cmd_base = ["iptables", "-t", "mangle", "-A", "OUTPUT"]

        if match_type == "port":
            # TCP veya UDP port
            proto = "tcp" if int(match_value) not in (53, 123, 5353) else "udp"
            cmd = cmd_base + ["-p", proto, "--dport", match_value,
                               "-j", "MARK", "--set-mark", hex(mark)]
        elif match_type == "proto":
            cmd = cmd_base + ["-p", match_value,
                               "-j", "MARK", "--set-mark", hex(mark)]
        elif match_type == "uid":
            cmd = cmd_base + ["-m", "owner", "--uid-owner", match_value,
                               "-j", "MARK", "--set-mark", hex(mark)]
        else:
            return False

        rc, _, err = self.run_command(cmd)
        if rc != 0:
            self._log.append(f"[red]iptables mark hatası: {err}[/red]")
            return False
        return True

    def _pr_cleanup(self):
        """Tüm NetForge policy routing kurallarını temizler."""
        # iptables mangle kurallarını temizle
        self.run_command(["iptables", "-t", "mangle", "-F", "OUTPUT"])

        # ip rule'ları temizle (mark 0x10-0x1F arası)
        for mark_val in range(0x10, 0x20):
            self.run_command([
                "ip", "rule", "del",
                "fwmark", hex(mark_val)
            ])

        # Routing table'ları temizle
        for table_id in range(self.PR_TABLE_BASE, self.PR_TABLE_BASE + 16):
            self.run_command(["ip", "route", "flush", "table", str(table_id)])

        self._log.append("[dim]Policy routing kuralları temizlendi.[/dim]")

    def action_policy_routing(self):
        """
        Policy Routing interaktif kurulum.

        Hazır senaryolar:
          A) Oyun modu    — UDP trafiği hızlı interface'e
          B) Güvenli mod  — SSH/HTTPS stabil interface'e
          C) İndirme modu — Yüksek port trafiği ikinci interface'e
          D) Temizle      — Tüm kuralları kaldır
          E) Durum        — Mevcut kuralları göster
        """
        self._log.append("[cyan]Policy Routing Modülü başlatılıyor...[/cyan]")

        # Mevcut kuralları göster
        rules = self._pr_list_rules()
        if rules:
            self._log.append(f"[dim]Mevcut {len(rules)} NetForge kuralı aktif[/dim]")
        else:
            self._log.append("[dim]Aktif NetForge kuralı yok[/dim]")

        # Interface listesi
        interfaces = self._pr_get_interfaces()
        if len(interfaces) < 1:
            self._log.append("[red]Aktif ağ arayüzü bulunamadı[/red]")
            return

        iface_names = [i["name"] for i in interfaces]
        self._log.append(f"[green]Arayüzler: {', '.join(iface_names)}[/green]")

        # Live durdurulmuş durumda — terminal girişi alabiliriz
        console.print("\n[bold cyan]═══ POLICY ROUTING KURULUM ═══[/bold cyan]\n")

        # Interface tablosu göster
        t = Table(show_header=True, header_style="bold cyan", box=None)
        t.add_column("#",     style="bold green", width=3)
        t.add_column("Arayüz", style="white")
        t.add_column("IP",     style="cyan")
        t.add_column("Gateway", style="dim white")
        for i, iface in enumerate(interfaces):
            t.add_row(str(i+1), iface["name"], iface["ip"], iface["gw"] or "[dim]?[/dim]")
        console.print(t)

        # Senaryo seçimi
        console.print("\n[bold]Senaryo seçin:[/bold]")
        console.print("  [green][A][/green] Oyun Modu     — UDP → hızlı arayüz")
        console.print("  [green][B][/green] Güvenli Mod   — SSH/HTTPS → stabil arayüz")
        console.print("  [green][C][/green] İndirme Modu  — Yüksek port → ikinci arayüz")
        console.print("  [green][D][/green] Tüm kuralları temizle")
        console.print("  [green][E][/green] Mevcut durumu göster")
        console.print("  [green][Q][/green] Geri dön\n")

        choice = console.input("[bold green]Seçim:[/bold green] ").strip().upper()

        if choice == "Q":
            self._log.append("[dim]Policy routing iptal edildi.[/dim]")
            return

        elif choice == "D":
            self._pr_cleanup()
            self._log.append("[bold yellow]Tüm policy routing kuralları kaldırıldı.[/bold yellow]")
            return

        elif choice == "E":
            rc, out, _ = self.run_command(["ip", "rule", "show"])
            console.print(f"\n[cyan]ip rule show:[/cyan]\n{out}\n")
            rc2, out2, _ = self.run_command(["iptables", "-t", "mangle", "-L", "OUTPUT", "-n", "--line-numbers"])
            console.print(f"[cyan]iptables mangle OUTPUT:[/cyan]\n{out2}\n")
            console.input("\n[dim]Devam için Enter...[/dim]")
            return

        # A, B, C için interface seçimi gerekli
        if len(interfaces) < 2 and choice in ("A", "B", "C"):
            self._log.append("[yellow]Bu senaryo için en az 2 arayüz gerekli[/yellow]")
            console.input("[dim]Devam için Enter...[/dim]")
            return

        if choice in ("A", "B", "C"):
            console.print("\n[bold]Birincil arayüz (stabil/hızlı) numarası:[/bold] ", end="")
            try:
                pri_idx = int(console.input("").strip()) - 1
                console.print("[bold]İkincil arayüz numarası:[/bold] ", end="")
                sec_idx = int(console.input("").strip()) - 1
                if not (0 <= pri_idx < len(interfaces)) or not (0 <= sec_idx < len(interfaces)):
                    raise ValueError
                if pri_idx == sec_idx:
                    raise ValueError
            except (ValueError, IndexError):
                self._log.append("[red]Geçersiz arayüz seçimi[/red]")
                return

            pri = interfaces[pri_idx]
            sec = interfaces[sec_idx]

            # Routing table'ları kur
            self._log.append(f"[dim]{pri['name']} için routing table kuruluyor...[/dim]")
            ok1 = self._pr_setup_table(pri["name"], self.PR_TABLE_BASE,     pri["gw"])
            self._log.append(f"[dim]{sec['name']} için routing table kuruluyor...[/dim]")
            ok2 = self._pr_setup_table(sec["name"], self.PR_TABLE_BASE + 1, sec["gw"])

            if not (ok1 and ok2):
                self._log.append("[red]Routing table kurulumu başarısız[/red]")
                return

            # Rule'ları ekle
            self._pr_add_rule(self.PR_MARK_BASE,     self.PR_TABLE_BASE)
            self._pr_add_rule(self.PR_MARK_BASE + 1, self.PR_TABLE_BASE + 1)

        if choice == "A":
            # Oyun modu: UDP → birincil (düşük gecikme), TCP bulk → ikincil
            self._pr_mark_traffic(self.PR_MARK_BASE,     "proto", "udp")
            self._pr_mark_traffic(self.PR_MARK_BASE + 1, "port",  "80")
            self._log.append(f"[bold green]Oyun Modu aktif![/bold green]")
            self._log.append(f"[green]UDP → {pri['name']} | HTTP → {sec['name']}[/green]")

        elif choice == "B":
            # Güvenli mod: SSH + HTTPS → birincil stabil
            self._pr_mark_traffic(self.PR_MARK_BASE, "port", "22")
            self._pr_mark_traffic(self.PR_MARK_BASE, "port", "443")
            self._log.append(f"[bold green]Güvenli Mod aktif![/bold green]")
            self._log.append(f"[green]SSH+HTTPS → {pri['name']} (stabil)[/green]")

        elif choice == "C":
            # İndirme modu: yüksek portlar (torrent, steam) → ikincil
            for port in ("6881", "6889", "27015", "27036"):
                self._pr_mark_traffic(self.PR_MARK_BASE + 1, "port", port)
            self._log.append(f"[bold green]İndirme Modu aktif![/bold green]")
            self._log.append(f"[green]P2P/Steam portları → {sec['name']}[/green]")

        else:
            self._log.append(f"[red]Geçersiz seçim: {choice}[/red]")

    BYPASS_MARK_RULE = ["iptables", "-I", "OUTPUT", "1", "-p", "tcp", "--dport", "443", "-m", "mark", "--mark", "0x1", "-j", "ACCEPT"]
    BYPASS_MARK_RULE_DELETE = ["iptables", "-D", "OUTPUT", "-p", "tcp", "--dport", "443", "-m", "mark", "--mark", "0x1", "-j", "ACCEPT"]
    NOTRACK_RULE = ["iptables", "-t", "raw", "-I", "OUTPUT", "1", "-p", "tcp", "--dport", "443", "-m", "mark", "--mark", "0x1", "-j", "NOTRACK"]
    NOTRACK_RULE_DELETE = ["iptables", "-t", "raw", "-D", "OUTPUT", "-p", "tcp", "--dport", "443", "-m", "mark", "--mark", "0x1", "-j", "NOTRACK"]
    NFQUEUE_RULE = ["iptables", "-A", "OUTPUT", "-p", "tcp", "--dport", "443", "-j", "NFQUEUE", "--queue-num", "0"]
    NFQUEUE_RULE_DELETE = ["iptables", "-D", "OUTPUT", "-p", "tcp", "--dport", "443", "-j", "NFQUEUE", "--queue-num", "0"]

    def _cleanup_rules(self):
        self.run_command(self.NFQUEUE_RULE_DELETE)
        self.run_command(self.BYPASS_MARK_RULE_DELETE)
        self.run_command(self.NOTRACK_RULE_DELETE)
        if self.command_exists("conntrack"):
            self.run_command(["conntrack", "-F"])

    def action_dpi_engine(self):
        if not self.require_command("iptables"):
            return
        engine = Path(__file__).parent / "DPI_Engine"
        if not engine.exists():
            self._log.append("[red]DPI Engine bulunamadı! gcc ile derleyin.[/red]")
            return
        if self.dpi_process is not None and self.dpi_process.poll() is None:
            self._log.append("[yellow]DPI Motoru durduruluyor...[/yellow]")
            try:
                os.killpg(os.getpgid(self.dpi_process.pid), signal.SIGTERM)
            except Exception:
                pass
            self._cleanup_rules()
            self.dpi_process = None
            self._log.append("[bold green]Motor Kapalı. Trafik normale döndü.[/bold green]")
            return
        self._log.append("[dim]Eski kurallar temizleniyor...[/dim]")
        self._cleanup_rules()
        for rule, name in [(self.NOTRACK_RULE, "NOTRACK"), (self.BYPASS_MARK_RULE, "Bypass Mark"), (self.NFQUEUE_RULE, "NFQUEUE")]:
            rc, _, err = self.run_command(rule)
            if rc != 0:
                self._log.append(f"[red]{name} kuralı kurulamadı: {err}[/red]")
                self._cleanup_rules()
                return
        self._log.append("[yellow]Trafik NFQUEUE'ya bağlandı. Motor Ateşleniyor![/yellow]")
        try:
            self.dpi_process = subprocess.Popen(
                [str(engine)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, preexec_fn=os.setsid
            )
            def log_reader():
                for line in iter(self.dpi_process.stdout.readline, ""):
                    if line:
                        self._log.append(f"[bold magenta]\[DPI][/bold magenta] [white]{line.strip()}[/white]")
            threading.Thread(target=log_reader, daemon=True).start()
        except Exception as e:
            self._log.append(f"[red]DPI Engine başlatılamadı: {e}[/red]")
            self._cleanup_rules()
            self.dpi_process = None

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

        layout = Layout()
        layout.split_column(
            Layout(name="header", size=3),
            Layout(name="body",   ratio=1),
            Layout(name="hint",   size=1),
        )
        layout["body"].split_row(
            Layout(name="left",  ratio=1),
            Layout(name="right", ratio=1),
        )
        layout["left"].split_column(
            Layout(name="mon_left", ratio=1),
            Layout(name="menu",     size=6),
        )
        layout["right"].split_column(
            Layout(name="mon_right", ratio=1),
            Layout(name="log",       size=6),
        )

        header_text = Text.assemble(
            ("N E T F O R G E ", "bold cyan"),
            ("// Ağ Manipülasyon Merkezi // ", "dim white"),
            (f"TTL: {ttl} | Iface: {iface} | ", "cyan"),
            (f"{blink} CANLI", "")
        )
        layout["header"].update(Panel(Align.center(header_text), border_style="green", padding=(0, 0)))

        dl_col = "bold green"  if dl > 524_288 else "green"
        ul_col = "bold yellow" if ul > 524_288 else "yellow"
        st = Table(box=None, show_header=False, padding=(0, 1), expand=True)
        st.add_column(ratio=1)
        st.add_column(ratio=1)
        st.add_row(f"▼ DL: [{dl_col}]{fmt_speed(dl)}[/{dl_col}]", f"▲ UL: [{ul_col}]{fmt_speed(ul)}[/{ul_col}]")
        st.add_row(f"[dim green]{speed_bar(dl)}[/dim green]", f"[dim yellow]{speed_bar(ul)}[/dim yellow]")
        st.add_row("", "")
        st.add_row(f"Toplam ▼: [cyan]{fmt_bytes(tdl)}[/cyan]", f"Toplam ▲: [cyan]{fmt_bytes(tul)}[/cyan]")
        st.add_row(f"TCP: [white]{tcp}[/white]", f"UDP: [white]{udp}[/white]")
        layout["mon_left"].update(Panel(st, title="[bold cyan]Hız Durumu[/bold cyan]", border_style="cyan", padding=(0, 0)))

        pt = Table(box=None, show_header=False, padding=(0, 1), expand=True)
        pt.add_column(ratio=3, no_wrap=True, overflow="ellipsis")
        pt.add_column(ratio=1, justify="right")
        if procs:
            mx = max((p[1]+p[2]) for p in procs) or 1
            for name, ptcp, pudp in procs[:4]:
                tot = ptcp + pudp
                bl  = int((tot / mx) * 5)
                bar = "[green]" + "▮"*bl + "[/green][dim]" + "▯"*(5-bl) + "[/dim]"
                pt.add_row(f"{bar} [white]{name}[/white]", f"[cyan]{ptcp}[/cyan]|[magenta]{pudp}[/magenta]")
        else:
            pt.add_row("[dim]Toplanıyor...[/dim]", "")
        layout["mon_right"].update(Panel(pt, title="[bold cyan]Aktif İşlemler[/bold cyan]", border_style="cyan", padding=(0, 0)))

        is_running = self.dpi_process is not None and self.dpi_process.poll() is None
        dpi_status = "[bold green](ÇALIŞIYOR)[/bold green]" if is_running else "[dim](Kapalı)[/dim]"

        menu_table = Table(show_header=False, box=None, padding=(0, 1), expand=True)
        menu_table.add_column(style="bold green", justify="right")
        menu_table.add_column(style="cyan", no_wrap=True)
        menu_table.add_column(style="bold green", justify="right")
        menu_table.add_column(style="cyan", no_wrap=True)
        menu_table.add_row("[1]", "Geçici TTL",  "[4]", "MTU Analizi")
        menu_table.add_row("[2]", "Kalıcı TTL",  "[5]", "Sistemi Temizle")
        menu_table.add_row("[3]", "Ağ Teşhisi",  "[6]", f"DPI Motoru {dpi_status}")
        menu_table.add_row("[7]", "[bold red]İnt. Kurtar[/bold red]", "[8]", "Policy Routing")
        menu_table.add_row("[0]", "[red]Çıkış[/red]", "", "")
        layout["menu"].update(Panel(menu_table, title="[dim]Komuta Modülleri[/dim]", border_style="cyan", padding=(0, 0)))

        log_table = Table(box=None, show_header=False, padding=(0, 1), expand=True)
        log_table.add_column(style="white", no_wrap=True, overflow="ellipsis")
        for line in list(self._log)[-4:] or ["[dim]— henüz çıktı yok —[/dim]"]:
            log_table.add_row(line)
        layout["log"].update(Panel(log_table, title="[bold cyan]● Sistem Logları[/bold cyan]", border_style="cyan", padding=(0, 0)))

        cmd_display = stats.get("pending_cmd", "")
        hint_text = (
            f"[bold green]>[/bold green] [white]{cmd_display}[/white]█"
            if cmd_display else
            "[dim]Komut gir [bold white][0-7][/bold white] + Enter[/dim]"
        )
        layout["hint"].update(Align.center(Text.from_markup(hint_text)))

        return layout

    def _start_stats_thread(self, stats: dict, stop_event: threading.Event):
        import socket as _socket

        def collect():
            prev = psutil.net_io_counters() if PSUTIL_AVAILABLE else None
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
                    stats["tcp"] = sum(1 for c in conns if c.type == _socket.SOCK_STREAM and c.status == "ESTABLISHED")
                    stats["udp"] = sum(1 for c in conns if c.type == _socket.SOCK_DGRAM)
                    pid_tcp, pid_udp = {}, {}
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

    def run(self):

        stats: dict = {
            "dl": 0.0, "ul": 0.0, "total_dl": 0, "total_ul": 0,
            "tcp": 0, "udp": 0, "procs": [], "ttl": "?", "iface": "?",
            "pending_cmd": "",
        }

        stop_event = threading.Event()

        if PSUTIL_AVAILABLE:
            self._start_stats_thread(stats, stop_event)
        else:
            rc, ttl_val, _ = self.run_command(["sysctl", "-n", "net.ipv4.ip_default_ttl"])
            stats["ttl"]   = ttl_val if rc == 0 else "?"
            stats["iface"] = self.get_interface() or "?"

        VALID = {"0","1","2","3","4","5","6","7","8"}
        tick  = 0

        live = Live(console=console, screen=True, vertical_overflow="crop", auto_refresh=False)

        actions = {
            "1": lambda: self.action_ttl_bypass(False),
            "2": lambda: self.action_ttl_bypass(True),
            "3": self.action_diagnostics,
            "4": self.action_mtu_fix,
            "5": self.action_revert,
            "6": self.action_dpi_engine,
            "7": self.action_fix_internet,
            "8": self.action_policy_routing,
        }

        try:
            live.start()

            while True:
                import sys as _sys
                import tty as _tty
                import termios as _termios
                import select as _select

                fd  = _sys.stdin.fileno()
                old = _termios.tcgetattr(fd)
                typed = ""
                raw   = ""

                try:
                    _tty.setcbreak(fd)
                    while True:
                        tick += 1
                        stats["pending_cmd"] = typed
                        live.update(self._build_main_screen(stats, tick))
                        live.refresh()

                        if _select.select([_sys.stdin], [], [], 0.25)[0]:
                            ch = _sys.stdin.read(1)
                            if ch in ("\r", "\n"):
                                raw = typed.strip()
                                break
                            elif ch in ("\x7f", "\x08"):
                                typed = typed[:-1]
                            elif ch == "\x03":
                                raise KeyboardInterrupt
                            elif ch.isprintable():
                                typed = ch
                finally:
                    _termios.tcsetattr(fd, _termios.TCSADRAIN, old)

                if raw == "0":
                    self._log.append("[cyan]Sistemden güvenli çıkış...[/cyan]")
                    stop_event.set()
                    live.stop()
                    sys.exit()

                if raw not in VALID:
                    self._log.append(f"[red]Geçersiz komut: '{raw}'[/red]")
                    continue

                self._log.append(f"[dim]─── [{raw}] modülü tetiklendi ───[/dim]")
                threading.Thread(target=actions[raw], daemon=True).start()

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