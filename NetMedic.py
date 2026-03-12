import subprocess
import time
import shutil
import json
from pathlib import Path


class NetMedic:

    # Captive portal tespiti için kullanılan referans URL'ler
    # Birden fazla kaynak kullanmak false-positive riskini azaltır
    CAPTIVE_CHECK_URLS = [
        ("http://connectivitycheck.gstatic.com/generate_204", [204]),
        ("http://detectportal.firefox.com/success.txt",       [200]),
    ]

    def __init__(self):
        self.resolved_dir  = Path("/etc/systemd/resolved.conf.d")
        self.resolved_conf = self.resolved_dir / "netforge_dns.conf"

    # ─────────────────────────────────────────────
    # YARDIMCI: GÜVENLİ KOMUT ÇALIŞTIRICISI
    # ─────────────────────────────────────────────

    def _run(self, cmd: list[str], timeout: int = 10) -> tuple[bool, str, str]:
        """
        Güvenli subprocess wrapper.

        Returns: (success, stdout, stderr)
        """
        if not shutil.which(cmd[0]):
            return False, "", f"Komut bulunamadı: {cmd[0]}"
        try:
            r = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout
            )
            return r.returncode == 0, r.stdout.strip(), r.stderr.strip()
        except subprocess.TimeoutExpired:
            return False, "", f"Zaman aşımı: {cmd[0]}"
        except Exception as e:
            return False, "", str(e)

    def _cmd(self, cmd: list[str], timeout: int = 10) -> bool:
        """Sadece başarı/başarısızlık döndüren kısayol."""
        ok, _, _ = self._run(cmd, timeout)
        return ok

    # ─────────────────────────────────────────────
    # TANI: AĞ KATMANI ANALİZİ
    # ─────────────────────────────────────────────

    def _get_interface(self) -> str | None:
        """Varsayılan rotanın kullandığı interface'i bulur."""
        ok, out, _ = self._run(["ip", "-j", "route", "show", "default"])
        if not ok or not out:
            return None
        try:
            return json.loads(out)[0].get("dev")
        except Exception:
            return None

    def _get_ip(self, iface: str) -> str | None:
        """Interface'e atanmış IP adresini döndürür."""
        ok, out, _ = self._run(["ip", "-j", "addr", "show", iface])
        if not ok or not out:
            return None
        try:
            addr_info = json.loads(out)[0].get("addr_info", [])
            for a in addr_info:
                if a.get("family") == "inet":
                    return a.get("local")
        except Exception:
            pass
        return None

    def _get_gateway(self) -> str | None:
        """Varsayılan gateway IP'sini döndürür."""
        ok, out, _ = self._run(["ip", "-j", "route", "show", "default"])
        if not ok or not out:
            return None
        try:
            return json.loads(out)[0].get("gateway")
        except Exception:
            return None

    def _ping(self, host: str, count: int = 1, timeout: int = 2) -> bool:
        return self._cmd(["ping", "-c", str(count), "-W", str(timeout), host])

    def _is_wifi(self, iface: str) -> bool:
        """Interface'in Wi-Fi olup olmadığını kontrol eder."""
        return Path(f"/sys/class/net/{iface}/wireless").exists()

    def diagnose(self) -> dict:
        """
        Ağın hangi katmanda kopuk olduğunu tespit eder.
        Returns: katman adı → bool/str sözlüğü
        """
        result = {
            "iface":        None,
            "iface_up":     False,
            "ip":           None,
            "gateway":      None,
            "gateway_ping": False,
            "dns":          False,
            "internet":     False,
            "captive":      None,   # True/False/None
            "is_wifi":      False,
        }

        # 1. Interface
        iface = self._get_interface()
        result["iface"] = iface
        if not iface:
            return result

        result["is_wifi"] = self._is_wifi(iface)

        # 2. Interface up mu?
        ok, out, _ = self._run(["ip", "-j", "link", "show", iface])
        if ok and out:
            try:
                flags = json.loads(out)[0].get("flags", [])
                result["iface_up"] = "UP" in flags
            except Exception:
                pass

        # 3. IP adresi var mı?
        result["ip"] = self._get_ip(iface)

        # 4. Gateway var mı ve ping atılabiliyor mu?
        gw = self._get_gateway()
        result["gateway"] = gw
        if gw:
            result["gateway_ping"] = self._ping(gw)

        # 5. DNS çalışıyor mu?
        ok, out, _ = self._run(["dig", "+short", "+time=2", "google.com"], timeout=4)
        if not ok or not out:
            # dig yoksa nslookup dene
            ok2, _, _ = self._run(["nslookup", "google.com"], timeout=4)
            result["dns"] = ok2
        else:
            result["dns"] = bool(out.strip())

        # 6. İnternet erişimi var mı?
        result["internet"] = self._ping("8.8.8.8", count=2)

        # 7. Captive portal var mı?
        if result["internet"] is False and result["gateway_ping"]:
            result["captive"] = self._check_captive_portal()

        return result

    def _check_captive_portal(self) -> bool | None:
        """
        Captive portal tespiti.
        - Google 204 endpoint: captive portal varsa farklı HTTP kodu döner
        - Firefox detect endpoint: yedek kontrol
        Returns: True=portal var, False=temiz internet, None=belirlenemedi
        """
        ok, _, _ = self._run(["curl", "--version"])
        if not ok:
            return None

        for url, expected_codes in self.CAPTIVE_CHECK_URLS:
            try:
                r = subprocess.run(
                    ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}",
                     "-m", "5", "--max-redirs", "0", url],
                    capture_output=True, text=True, timeout=8
                )
                code = r.stdout.strip()
                if code.isdigit():
                    if int(code) in expected_codes:
                        return False  # Beklenen kod → temiz bağlantı
                    elif int(code) in (301, 302, 303, 307, 200):
                        return True   # Yönlendirme → captive portal
            except Exception:
                continue

        return None

    # ─────────────────────────────────────────────
    # DNS ZIRHI YÖNETİMİ
    # ─────────────────────────────────────────────

    def _has_systemd_resolved(self) -> bool:
        ok, out, _ = self._run(["systemctl", "is-active", "systemd-resolved"])
        return out.strip() == "active"

    def _flush_dns(self):
        """DNS önbelleğini mevcut sisteme göre temizler."""
        if self._has_systemd_resolved():
            self._cmd(["resolvectl", "flush-caches"])
        # nscd varsa onu da temizle
        if shutil.which("nscd"):
            self._cmd(["nscd", "-i", "hosts"])

    def _apply_dns_shield(self):
        """DoT (DNS over TLS) ile şifreli DNS kurar."""
        if not self._has_systemd_resolved():
            return False
        try:
            self.resolved_dir.mkdir(parents=True, exist_ok=True)
            self.resolved_conf.write_text(
                "[Resolve]\n"
                "DNS=1.1.1.1#cloudflare-dns.com 8.8.8.8#dns.google\n"
                "FallbackDNS=9.9.9.9#dns.quad9.net\n"
                "DNSOverTLS=opportunistic\n"
                "DNSSEC=allow-downgrade\n"
            )
            self._cmd(["systemctl", "restart", "systemd-resolved"])
            self._flush_dns()
            return True
        except Exception:
            return False

    def remove_dns_shield(self):
        """Captive portal tespit edildiğinde DNS zırhını söker."""
        if self.resolved_conf.exists():
            self.resolved_conf.unlink()
        if self._has_systemd_resolved():
            self._cmd(["systemctl", "restart", "systemd-resolved"])
        self._flush_dns()

    # ─────────────────────────────────────────────
    # ANA ONARIM: AKILLI TEDAVİ PROTOKOLÜ
    # ─────────────────────────────────────────────

    def heal_network(self):
        """
        Önce tanı koyar, sonra sorunun katmanına göre hedefli tedavi uygular.
        Gereksiz adımları atlar — tüm kuralları silmez, var olan DPI kurallarına dokunmaz.
        """

        # ── ADIM 0: TANI ──
        yield "[bold cyan]━━ Ağ Tanı Sistemi Başlatılıyor ━━[/bold cyan]"
        diag = self.diagnose()

        iface   = diag["iface"]
        is_wifi = diag["is_wifi"]

        if not iface:
            yield "[bold red]✘ Hiçbir aktif ağ arabirimi bulunamadı![/bold red]"
            yield "[yellow]Kablo takılı mı? Wi-Fi kartı algılanıyor mu?[/yellow]"
            return

        iface_type = "Wi-Fi" if is_wifi else "Ethernet"
        yield f"[dim]Arabirim: [white]{iface}[/white] ({iface_type})[/dim]"

        # Tanı özetini logla
        layers = [
            ("Arabirim UP",   diag["iface_up"]),
            ("IP Adresi",     bool(diag["ip"])),
            ("Gateway Ping",  diag["gateway_ping"]),
            ("DNS",           diag["dns"]),
            ("İnternet",      diag["internet"]),
        ]
        for name, ok in layers:
            icon = "[green]✔[/green]" if ok else "[red]✘[/red]"
            yield f"  {icon} {name}"

        # Sorun yok mu?
        if diag["internet"] and diag["dns"]:
            yield "[bold green]✔ Ağ sağlıklı görünüyor![/bold green]"
            yield "[dim]Bağlantı sorununuz uygulama katmanında olabilir.[/dim]"
            return

        yield ""
        yield "[bold yellow]━━ Onarım Başlıyor ━━[/bold yellow]"

        # ── ADIM 1: ROTA VE ARP TEMİZLİĞİ ──
        yield "[cyan]1: ARP ve rota önbellekleri temizleniyor...[/cyan]"
        self._cmd(["ip", "-s", "-s", "neigh", "flush", "all"])
        self._cmd(["ip", "route", "flush", "cache"])

        # ── ADIM 2: SADECE GEREKLİ CONNTRACK TEMİZLİĞİ ──
        # iptables -F YOK — DPI Engine kurallarına dokunmuyoruz
        yield "[cyan]2: Kilitlenmiş bağlantı kayıtları temizleniyor...[/cyan]"
        if shutil.which("conntrack"):
            self._cmd(["conntrack", "-F"])

        # ── ADIM 3: ARABIRIM SORUNU ──
        if not diag["iface_up"] or not diag["ip"]:
            yield "[cyan]3: Arabirim yeniden başlatılıyor...[/cyan]"

            if is_wifi:
                # Wi-Fi: NetworkManager üzerinden
                ok = self._cmd(["nmcli", "radio", "wifi", "off"])
                if ok:
                    time.sleep(1.5)
                    self._cmd(["nmcli", "radio", "wifi", "on"])
            else:
                # Ethernet: ip link down/up
                self._cmd(["ip", "link", "set", iface, "down"])
                time.sleep(0.5)
                self._cmd(["ip", "link", "set", iface, "up"])

            # NetworkManager'ı restart et
            self._cmd(["systemctl", "restart", "NetworkManager"])
            yield "[dim]IP ataması bekleniyor (4 saniye)...[/dim]"
            time.sleep(4)

            # Yeni IP'yi kontrol et
            new_ip = self._get_ip(iface)
            if new_ip:
                yield f"[green]✔ IP atandı: {new_ip}[/green]"
            else:
                yield "[red]✘ IP ataması başarısız. DHCP lease alınamıyor olabilir.[/red]"
                return
        else:
            yield "[dim]3: Arabirim ve IP sağlıklı, atlandı.[/dim]"

        # ── ADIM 4: TCP OPTİMİZASYONU ──
        yield "[cyan]4: TCP BBR algoritması aktif ediliyor...[/cyan]"
        self._cmd(["sysctl", "-w", "net.core.default_qdisc=fq"])
        self._cmd(["sysctl", "-w", "net.ipv4.tcp_congestion_control=bbr"])

        # ── ADIM 5: DNS ──
        if not diag["dns"]:
            yield "[cyan]5: Şifreli DNS (DoT) kuruluyor...[/cyan]"
            ok = self._apply_dns_shield()
            if ok:
                yield "[green]✔ DNS zırhı kuruldu (1.1.1.1 DoT)[/green]"
            else:
                # systemd-resolved yoksa resolv.conf'u elle yaz
                yield "[yellow]systemd-resolved bulunamadı, resolv.conf güncelleniyor...[/yellow]"
                try:
                    Path("/etc/resolv.conf").write_text(
                        "nameserver 1.1.1.1\nnameserver 8.8.8.8\nnameserver 9.9.9.9\n"
                    )
                    yield "[green]✔ resolv.conf güncellendi[/green]"
                except Exception as e:
                    yield f"[red]✘ DNS güncellenemedi: {e}[/red]"
        else:
            yield "[dim]5: DNS sağlıklı, atlandı.[/dim]"

        # ── ADIM 6: CAPTIVE PORTAL KONTROLÜ ──
        yield "[cyan]6: Captive Portal taraması yapılıyor...[/cyan]"
        portal = self._check_captive_portal()

        if portal is True:
            self.remove_dns_shield()
            yield "[bold red]⚠ GSBWifi / İBBWifi tarzı giriş ağı tespit edildi![/bold red]"
            yield "[yellow]DNS Zırhı otomatik devreden çıkarıldı.[/yellow]"
            yield "[white]Giriş ekranını açmak için: [bold]http://neverssl.com[/bold][/white]"
        elif portal is False:
            yield "[green]✔ Captive portal yok, doğrudan internetteyiz.[/green]"
        else:
            yield "[dim]Captive portal durumu belirlenemedi (curl yok veya timeout).[/dim]"

        # ── SONUÇ RAPORU ──
        yield ""
        yield "[bold cyan]━━ Onarım Sonrası Tanı ━━[/bold cyan]"
        diag2 = self.diagnose()

        results = [
            ("Gateway Ping", diag["gateway_ping"], diag2["gateway_ping"]),
            ("DNS",          diag["dns"],          diag2["dns"]),
            ("İnternet",     diag["internet"],      diag2["internet"]),
        ]

        all_ok = True
        for name, before, after in results:
            b_icon = "[green]✔[/green]" if before else "[red]✘[/red]"
            a_icon = "[green]✔[/green]" if after  else "[red]✘[/red]"
            change = "[bold green]↑ DÜZELDİ[/bold green]" if (not before and after) else \
                     "[bold red]↓ BOZULDU[/bold red]"  if (before and not after)  else ""
            yield f"  {name}: {b_icon} → {a_icon} {change}"
            if not after:
                all_ok = False

        yield ""
        if all_ok:
            yield "[bold green]✔ Tüm katmanlar sağlıklı. Bağlantı restore edildi![/bold green]"
        else:
            yield "[bold yellow]⚠ Bazı sorunlar devam ediyor.[/bold yellow]"
            yield "[dim]ISS kaynaklı sorun veya donanım arızası olabilir.[/dim]"