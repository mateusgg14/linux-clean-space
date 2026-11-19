# Packaging (rascunho)

Arquivos de referência para distribuição do ClearSpace.

## Observações
- Entrypoint desktop: `main.py` (PyWebView), que importa `armazenamento.py` do mesmo diretório.
- Dependências de runtime variam por distro (ex.: `webkit2gtk` 4.1 vs 6.0, nomes de pacotes `python-gobject`/`gi`).
- O app armazena dados do usuário em `~/.local/share/cachy-storage/` (preservar entre atualizações; não remover em upgrades).
- Validar em sessão gráfica com GTK/WebKitGTK compatível antes de publicar pacotes.

## Conteúdo
- `PKGBUILD`: exemplo base para Arch/CachyOS (ajustar `source`, checksums e dependências conforme release).
- `cachy-storage.desktop`: arquivo desktop de referência.
- `clearspace-logo.svg` / `clearspace-logo.png`: logo do app (pinguim jogando papel na lixeira). O SVG também está embutido em `armazenamento.py` (`LOGO_SVG`); se mudar o logo, atualize os dois.
