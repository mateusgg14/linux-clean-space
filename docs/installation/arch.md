# Instalação no Arch Linux e CachyOS

Guia para instalar o **Linux Clean Space 1.5.0** no Arch Linux, CachyOS e derivados.

> No Arch e no CachyOS, instale compilando com o PKGBUILD publicado na release.

## Requisitos

O pacote depende de:

- `python`
- `python-pywebview` (repositório `extra`)
- `python-gobject`
- `gtk3`
- `webkit2gtk-4.1`

Opcionais:

- `pacman-contrib` — limpeza segura do cache do pacman;
- `flatpak` — listagem, limpeza e desinstalação de aplicativos Flatpak;
- `smartmontools` — leitura SMART e testes do disco;
- `btrfs-progs` — informações de volumes Btrfs;
- `polkit` — autorização gráfica via `pkexec`;
- `xdg-utils` — abrir pastas no gerenciador de arquivos;
- `android-tools` (`adb`) — gerenciamento de celular Android na seção *Celular*;
- `libayatana-appindicator` — ícone na bandeja quando o modo em segundo plano está ativo.

## Compilar e instalar com o PKGBUILD

O PKGBUILD e o arquivo de instalação são publicados como assets da release. Baixe os dois no mesmo diretório:

```bash
mkdir -p ~/linux-clean-space-arch
cd ~/linux-clean-space-arch
curl -LO https://github.com/mateusgg14/linux-clean-space/releases/latest/download/PKGBUILD
curl -LO https://github.com/mateusgg14/linux-clean-space/releases/latest/download/linux-clean-space.install
```

Se ainda não tiver as ferramentas de compilação:

```bash
sudo pacman -S --needed base-devel
```

Compile e instale:

```bash
makepkg -si
```

O PKGBUILD baixa o tarball de fontes da release, confere o SHA-256 e instala o programa, o atalho, o ícone e a licença.

## Executar

Pelo menu de aplicativos, procure por **Linux Clean Space**, ou pelo terminal:

```bash
linux-clean-space
```

Conferir a versão:

```bash
linux-clean-space --versao
```

Saída esperada:

```text
Linux Clean Space 1.5.0
```

## Atualizar

A partir da `1.5.0`, o aplicativo também suporta **atualização nativa via `pacman` diretamente pela interface** (em **Verificar atualizações**).

Se preferir atualizar manualmente com o PKGBUILD da nova versão:

```bash
cd ~/linux-clean-space-arch
# substitua o PKGBUILD e o .install pelos da nova release
makepkg -si
```

Os dados do usuário em `~/.local/share/linux-clean-space` são preservados durante a atualização. Não há migração destrutiva de dados.

## Remover

```bash
sudo pacman -Rns linux-clean-space
```

Isso remove o programa e as dependências que não são mais necessárias. Os dados locais do usuário permanecem. Para removê-los também:

```bash
rm -rf ~/.local/share/linux-clean-space
```

## Solução de problemas

**`python-pywebview` não encontrado**
Confirme que o repositório `extra` está ativo e instale:

```bash
sudo pacman -S python-pywebview python-gobject gtk3 webkit2gtk-4.1
```

**A janela não abre**
Execute pelo terminal para ver o erro:

```bash
linux-clean-space
```

Teste as importações:

```bash
python3 -c "import webview, gi; gi.require_version('WebKit2', '4.1'); print('ok')"
```

**SMART indisponível**
Instale o `smartmontools` e verifique se o disco expõe os dados:

```bash
sudo pacman -S smartmontools
sudo smartctl -a /dev/sdX
```

Substitua `/dev/sdX` pelo dispositivo correto, obtido com `lsblk`.

**Flatpak não aparece**
Instale o Flatpak e reinicie o aplicativo:

```bash
sudo pacman -S flatpak
```

## Instalar a partir do código-fonte (sem pacote)

```bash
sudo pacman -S --needed python python-pywebview python-gobject gtk3 webkit2gtk-4.1 git
git clone https://github.com/mateusgg14/linux-clean-space.git
cd linux-clean-space
python3 src/main.py
```

Para criar um atalho no menu do usuário:

```bash
python3 src/main.py --instalar
```

Para remover:

```bash
python3 src/main.py --desinstalar
```
