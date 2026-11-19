#!/usr/bin/env python3
"""
Entry point nativo PyWebView para ClearSpace.
Preserva o backend existente em armazenamento.py inalterado.
"""
import argparse
import sys
import os
import threading
import time
from pathlib import Path
import webbrowser


# Adiciona o diretório do script ao path para importar armazenamento
script_dir = Path(__file__).parent.absolute()
sys.path.insert(0, str(script_dir))

# Fallback para ambiente de desenvolvimento: se não achou armazenamento.py aqui, tenta na pasta do projeto
if not Path(script_dir / "armazenamento.py").exists():
    dev_path = Path("/home/mateus/armazenamento-work/")
    if dev_path.exists():
        sys.path.insert(0, str(dev_path))

# Importa o backend existente
import armazenamento as backend

# Referência global à janela para single-instance focus
_window_ref = None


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
    """Thread que verifica periodicamente se houve request de foco."""
    last_check = 0
    while True:
        time.sleep(1)
        try:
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
        backend.DATA_DIR.mkdir(parents=True, exist_ok=True)
        destino = backend.DATA_DIR / "linux-clean-space.svg"
        if not destino.exists() or destino.read_text(encoding="utf-8") != backend.LOGO_SVG:
            destino.write_text(backend.LOGO_SVG, encoding="utf-8")
        import gi
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf
        GdkPixbuf.Pixbuf.new_from_file(str(destino))  # valida o suporte a SVG
        return str(destino)
    except Exception:
        return None


def main():
    global _window_ref

    parser = argparse.ArgumentParser(description="ClearSpace — Storage manager for Linux")
    parser.add_argument("--no-browser", action="store_true", help="não abre janela, só imprime o endereço")
    parser.add_argument("--dry-run", action="store_true", help="limpar só simula")
    parser.add_argument("--keep-alive", action="store_true", help="não encerra ao fechar a janela")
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
        url = existente.get("url") if isinstance(existente, dict) else ""
        if url:
            print(f"O Linux Clean Space já está aberto em: {url}")
            if not args.no_browser:
                _signal_focus_to_existing()
                # Abre no navegador apenas como fallback extremo
                # webbrowser.open(url) 
        else:
            print("O Linux Clean Space já está em execução.")
        return 0

    srv = None
    try:
        # Inicia servidor HTTP (backend inicializa categorias/pastas/ícones e grava instance.json)
        srv, url, servidor = backend._run_server(args)
        if srv is None:
            return 1

        PORT = srv.server_address[1]

        if args.no_browser:
            print(f"ClearSpace rodando em: {url}\nCtrl+C para encerrar.", flush=True)
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                pass
        else:
            # Cria janela nativa PyWebView
            import webview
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
                focus=True,
                resizable=True,
                background_color="#000000",
            )

            # Guarda de fechamento: avisa se houver operação crítica em andamento
            def ao_fechar():
                try:
                    if hasattr(backend, "está_ocupado") and backend.está_ocupado():
                        window.evaluate_js(
                            "alert('Atenção: há uma operação de disco em andamento.\\n"
                            "Fechar agora pode interromper a operação.')"
                        )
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
                localization={
                    'global.quit': 'Sair',
                    'global.close': 'Fechar',
                },
                debug=False,
                private_mode=False,
                storage_path=str(backend.DATA_DIR),
                icon=_icone_janela(),
            )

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