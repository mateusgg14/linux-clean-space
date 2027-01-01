#!/usr/bin/env python3
"""
Entry point nativo PyWebView para Linux Clean Space.

Cuida da janela nativa, da linha de comando e da instância única; o backend e
a interface local ficam em armazenamento.py.
"""
import argparse
import sys
import os
import threading
import time
from pathlib import Path

# Identidade do aplicativo no ambiente gráfico (WM_CLASS / app id).
try:
    import gi
    from gi.repository import GLib
    GLib.set_prgname("linux-clean-space")
    GLib.set_application_name("Linux Clean Space")
except Exception:
    pass


# Adiciona o diretório do script ao path para importar armazenamento
script_dir = Path(__file__).parent.absolute()
sys.path.insert(0, str(script_dir))

# Importa o backend existente
import armazenamento as backend

# Referência global à janela para single-instance focus e bandeja
_window_ref = None
_tray_ref = None
_tray_enum = None
_force_quit = False


def _sync_tray_status(ativo):
    """Mostra ou oculta o ícone da bandeja conforme a configuração segundo_plano."""
    global _tray_ref, _tray_enum
    if not _tray_ref or not _tray_enum:
        return
    try:
        from gi.repository import GLib
        st = _tray_enum.ACTIVE if ativo else _tray_enum.PASSIVE
        GLib.idle_add(_tray_ref.set_status, st)
    except Exception:
        pass


def _iniciar_bandeja(window):
    """Cria o ícone da bandeja do sistema (AyatanaAppIndicator3 / AppIndicator3) no thread GTK."""
    def _criar():
        global _tray_ref, _tray_enum
        try:
            import gi
            gi.require_version("Gtk", "3.0")
            from gi.repository import Gtk
            ind_mod = None
            for ns in ("AyatanaAppIndicator3", "AppIndicator3"):
                try:
                    gi.require_version(ns, "0.1")
                    ind_mod = __import__(f"gi.repository.{ns}", fromlist=[ns])
                    break
                except Exception:
                    continue
            if ind_mod is None:
                try:
                    window.show()
                except Exception:
                    pass
                return False
            ind = ind_mod.Indicator.new(
                "linux-clean-space",
                "linux-clean-space",
                ind_mod.IndicatorCategory.APPLICATION_STATUS,
            )
            ind.set_title("Linux Clean Space")
            menu = Gtk.Menu()

            def _run_bg(fn):
                threading.Thread(target=fn, daemon=True).start()

            def _abrir(_item):
                def _job():
                    try:
                        window.show()
                        window.restore()
                        window.set_focus()
                    except Exception:
                        pass
                _run_bg(_job)

            def _config(_item):
                def _job():
                    try:
                        window.show()
                        window.restore()
                        window.set_focus()
                        time.sleep(0.15)
                        window.evaluate_js("S.view='settings';render();")
                    except Exception:
                        pass
                _run_bg(_job)

            def _check_upd(_item):
                def _job():
                    try:
                        window.show()
                        window.restore()
                        window.set_focus()
                        time.sleep(0.15)
                        window.evaluate_js("checkUpdates(true);")
                    except Exception:
                        pass
                _run_bg(_job)

            def _sair(_item):
                global _force_quit
                _force_quit = True
                try:
                    ind.set_status(ind_mod.IndicatorStatus.PASSIVE)
                except Exception:
                    pass
                def _job():
                    try:
                        window.destroy()
                    except Exception:
                        os._exit(0)
                _run_bg(_job)

            def _analisar(_item):
                def _job():
                    try:
                        backend.executar_analise_segundo_plano(forcar=True)
                    except Exception:
                        pass
                _run_bg(_job)

            for rotulo, fn in (
                ("Abrir Linux Clean Space", _abrir),
                ("Analisar agora", _analisar),
                ("Verificar atualizações", _check_upd),
                ("Configurações", _config),
            ):
                mi = Gtk.MenuItem(label=rotulo)
                mi.connect("activate", fn)
                menu.append(mi)
            menu.append(Gtk.SeparatorMenuItem())
            mi_sair = Gtk.MenuItem(label="Sair")
            mi_sair.connect("activate", _sair)
            menu.append(mi_sair)
            menu.show_all()
            ind.set_menu(menu)

            ativo = bool(backend.ler_config().get("segundo_plano"))
            ind.set_status(ind_mod.IndicatorStatus.ACTIVE if ativo else ind_mod.IndicatorStatus.PASSIVE)
            _tray_ref = ind
            _tray_enum = ind_mod.IndicatorStatus
        except Exception:
            try:
                window.show()
            except Exception:
                pass
        return False

    try:
        from gi.repository import GLib
        GLib.idle_add(_criar)
    except Exception:
        pass


def _focus_existing_window():
    """Tenta dar foco na janela existente."""
    global _window_ref
    if _window_ref:
        try:
            _window_ref.restore()
            _window_ref.show()
            _window_ref.set_focus()
        except Exception:
            pass


def _signal_focus_to_existing():
    """Sinaliza para a instância existente dar foco (via instance.json)."""
    try:
        data = backend._ler_json(backend.DATA_DIR / "instance.json", {})
        if isinstance(data, dict):
            data["focus_requested"] = True
            data["focus_time"] = int(time.time())
            backend._gravar_json(backend.DATA_DIR / "instance.json", data)
    except OSError:
        pass


def _poll_focus_request(window):
    """Thread que verifica periodicamente pedidos de foco, bandeja e análise leve em segundo plano."""
    last_check = 0
    last_bg = None
    last_bg_scan = 0.0
    while True:
        time.sleep(1)
        try:
            cfg = backend.ler_config()
            bg_now = bool(cfg.get("segundo_plano"))
            if bg_now != last_bg:
                last_bg = bg_now
                _sync_tray_status(bg_now)
            if bg_now and cfg.get("analise_segundo_plano", True):
                intervalo_s = max(3600, int(cfg.get("intervalo_analise_h") or 6) * 3600)
                agora_m = time.monotonic()
                if last_bg_scan == 0.0:
                    last_bg_scan = agora_m - intervalo_s + 20  # primeira checagem 20s após iniciar
                elif (agora_m - last_bg_scan) >= intervalo_s:
                    last_bg_scan = agora_m
                    threading.Thread(target=backend.executar_analise_segundo_plano, kwargs={"forcar": False}, daemon=True).start()
            data = backend._ler_json(backend.DATA_DIR / "instance.json", {})
            if isinstance(data, dict):
                focus_time = data.get("focus_time", 0)
                if focus_time > last_check and data.get("focus_requested"):
                    last_check = focus_time
                    # Limpa o flag
                    data["focus_requested"] = False
                    backend._gravar_json(backend.DATA_DIR / "instance.json", data)
                    
                    # Foco REAL na janela nativa
                    window.restore()
                    window.show()
                    window.set_focus()
        except Exception:
            pass


def _icone_janela():
    """Grava o logo em DATA_DIR e devolve o caminho, se o GTK conseguir carregar o SVG."""
    try:
        backend._garantir_dir_privado(backend.DATA_DIR)
        destino = backend.DATA_DIR / "linux-clean-space.svg"
        if not destino.exists() or destino.read_text(encoding="utf-8") != backend.LOGO_SVG:
            destino.write_text(backend.LOGO_SVG, encoding="utf-8")
            os.chmod(destino, 0o600)
        import gi
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf
        GdkPixbuf.Pixbuf.new_from_file(str(destino))  # valida o suporte a SVG
        return str(destino)
    except Exception:
        return None


def _garantir_icone_wayland(home=None, system_dirs=None):
    """Registra ícone e .desktop oculto (NoDisplay=true) quando não há atalho instalado.

    No Wayland (KDE/KWin, GNOME), o compositor ignora o ícone da janela GTK e resolve
    o ícone exclusivamente via app_id -> <app_id>.desktop -> Icon em hicolor. Sem isso,
    a janela exibe o ícone genérico "W" do Wayland ao rodar do código-fonte ou AppImage.
    Não sobrescreve um .desktop existente (de pacote nativo ou --instalar).
    """
    base_home = Path(home) if home is not None else Path(os.environ.get("HOME") or Path.home())
    if system_dirs is None:
        system_dirs = (
            Path("/usr/share/applications"),
            Path("/usr/local/share/applications"),
        )
    desktop_user = base_home / ".local/share/applications/linux-clean-space.desktop"
    for d in (*system_dirs, desktop_user.parent):
        if (Path(d) / "linux-clean-space.desktop").exists():
            return False

    try:
        icon_root = base_home / ".local/share/icons/hicolor"
        svg_dest = icon_root / "scalable/apps/linux-clean-space.svg"
        svg_dest.parent.mkdir(parents=True, exist_ok=True)
        if not svg_dest.exists() or svg_dest.read_text(encoding="utf-8") != backend.LOGO_SVG:
            svg_dest.write_text(backend.LOGO_SVG, encoding="utf-8")

        # Copia PNGs se disponíveis (AppImage ou repositório local)
        candidatos_icones = [
            script_dir.parent / "assets/icons",
            script_dir.parent / "icons/hicolor",
        ]
        for tamanho in (16, 32, 48, 64, 128, 256, 512):
            png_dest = icon_root / f"{tamanho}x{tamanho}/apps/linux-clean-space.png"
            if png_dest.exists():
                continue
            for base_src in candidatos_icones:
                cand1 = base_src / f"linux-clean-space-{tamanho}.png"
                cand2 = base_src / f"{tamanho}x{tamanho}/apps/linux-clean-space.png"
                src_png = cand1 if cand1.is_file() else (cand2 if cand2.is_file() else None)
                if src_png is not None:
                    png_dest.parent.mkdir(parents=True, exist_ok=True)
                    png_dest.write_bytes(src_png.read_bytes())
                    break

        desktop_user.parent.mkdir(parents=True, exist_ok=True)
        exec_alvo = os.environ.get("APPIMAGE") or str(Path(__file__).resolve())
        exec_cmd = f'"{exec_alvo}"' if " " in exec_alvo else exec_alvo
        desktop_user.write_text(
            "# Gerado automaticamente para ícone Wayland; substituído por --instalar\n"
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Linux Clean Space\n"
            f"Exec={exec_cmd}\n"
            "Icon=linux-clean-space\n"
            "NoDisplay=true\n"
            "Terminal=false\n"
            "StartupWMClass=linux-clean-space\n",
            encoding="utf-8",
        )
        if backend.tem("gtk-update-icon-cache"):
            backend.run(["gtk-update-icon-cache", "-f", "-t", str(icon_root)], 10)
        if backend.tem("update-desktop-database"):
            backend.run(["update-desktop-database", str(desktop_user.parent)], 10)
        return True
    except OSError:
        return False


def _configurar_icone_gtk(icone_path):
    """Define ícone padrão GTK (nome no tema hicolor + fallback por arquivo para X11)."""
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
        Gtk.Window.set_default_icon_name("linux-clean-space")
        if icone_path:
            Gtk.Window.set_default_icon_from_file(icone_path)
    except Exception:
        pass


def main():
    global _window_ref

    parser = argparse.ArgumentParser(description="Linux Clean Space — Storage manager for Linux")
    parser.add_argument("--no-browser", action="store_true", help="não abre janela, só imprime o endereço")
    parser.add_argument("--dry-run", action="store_true", help="limpar só simula")
    parser.add_argument("--keep-alive", action="store_true", help="não encerra ao fechar a janela")
    parser.add_argument("--background", action="store_true", help="inicia minimizado na bandeja do sistema")
    parser.add_argument("--instalar", action="store_true", help="cria o atalho no menu de aplicativos")
    parser.add_argument("--desinstalar", action="store_true", help="remove o atalho e a cópia instalada")
    parser.add_argument("--port", type=int, default=0, help="porta do servidor (0 = automática)")
    parser.add_argument("--versao", action="store_true", help="mostra a versão e sai")
    args = parser.parse_args()

    if args.versao:
        print(f"Linux Clean Space {backend.VERSAO}")
        return 0

    if args.instalar:
        return backend.instalar()
    if args.desinstalar:
        return backend.desinstalar()

    backend.DRY = args.dry_run
    backend.KEEP_ALIVE = args.keep_alive

    # Instância única
    trava, existente = backend._adquirir_instancia()
    if not trava:
        print("O Linux Clean Space já está em execução.")
        if not args.no_browser:
            _signal_focus_to_existing()
        return 0

    srv = None
    try:
        # Inicia servidor HTTP (backend inicializa categorias/pastas/ícones e grava instance.json)
        srv, url, servidor = backend._run_server(args)
        if srv is None:
            return 1

        PORT = srv.server_address[1]

        if args.no_browser:
            print(f"Linux Clean Space rodando em: {url}\nCtrl+C para encerrar.", flush=True)
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                pass
        else:
            # O projeto usa GTK/WebKitGTK; evita a tentativa (e o ruído) do
            # backend Qt em sessões KDE.
            os.environ.setdefault("PYWEBVIEW_GUI", "gtk")
            _garantir_icone_wayland()
            icone = _icone_janela()
            _configurar_icone_gtk(icone)
            # Cria janela nativa PyWebView
            import webview
            iniciar_oculto = bool(args.background and backend.ler_config().get("segundo_plano"))
            window = webview.create_window(
                title="Linux Clean Space",
                url=url,
                width=1200,
                height=800,
                min_size=(900, 600),
                text_select=True,
                frameless=False,
                easy_drag=True,
                shadow=True,
                focus=not iniciar_oculto,
                hidden=iniciar_oculto,
                resizable=True,
                background_color="#000000",
            )

            # Guarda de fechamento: minimiza para bandeja se segundo_plano estiver ativo,
            # ou pede confirmação se houver operação crítica em andamento.
            def ao_fechar():
                try:
                    if not _force_quit and _tray_ref is not None and bool(backend.ler_config().get("segundo_plano")):
                        _sync_tray_status(True)
                        threading.Thread(target=window.hide, daemon=True).start()
                        return False
                    if hasattr(backend, "está_ocupado") and backend.está_ocupado():
                        titulo = "Operação em andamento"
                        msg = (
                            "Há uma operação de disco ou pacote em andamento.\n"
                            "Fechar agora pode interromper a operação.\n\n"
                            "Deseja fechar mesmo assim?"
                        )
                        if hasattr(window, "create_confirmation_dialog"):
                            return bool(window.create_confirmation_dialog(titulo, msg))
                        window.evaluate_js(
                            "confirm('Há uma operação em andamento. Fechar agora pode interrompê-la.')"
                        )
                        return False
                except Exception:
                    pass
                return True

            if hasattr(window, "events") and hasattr(window.events, "closing"):
                window.events.closing += ao_fechar

            global _window_ref
            _window_ref = window

            # Inicia thread de polling de foco
            focus_thread = threading.Thread(target=_poll_focus_request, args=(window,), daemon=True)
            focus_thread.start()

            # Inicia loop GTK (bloqueia até fechar)
            webview.start(
                func=_iniciar_bandeja,
                args=(window,),
                localization={
                    'global.quit': 'Sair',
                    'global.close': 'Fechar',
                },
                debug=False,
                private_mode=False,
                storage_path=str(backend.DATA_DIR),
                icon=icone,
            )
            if args.keep_alive:
                print(f"Janela fechada. Servidor ainda ativo em: {url}\nCtrl+C para encerrar.",
                      flush=True)
                try:
                    while True:
                        time.sleep(1)
                except KeyboardInterrupt:
                    pass

        return 0

    finally:
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        backend._liberar_instancia()


if __name__ == "__main__":
    sys.exit(main())