# Instalação via AppImage

Guia para executar o **Linux Clean Space 1.0.0** como AppImage.

> **Status de validação:** o AppImage foi gerado e testado no CachyOS com `--versao`, servidor local e `/api/health`. A janela nativa a partir do AppImage não foi testada nesta preparação. O AppImage **não é totalmente autocontido**: ele inclui o código do aplicativo e o pywebview, mas usa o Python, o PyGObject, o GTK 3 e o WebKitGTK 4.1 do sistema.

## Requisitos do sistema

O AppImage precisa de:

- Python 3.10 ou mais recente;
- PyGObject;
- GTK 3;
- WebKitGTK 4.1;
- `xdg-utils` (para abrir pastas no gerenciador de arquivos).

Instale conforme sua distribuição:

```bash
# Arch Linux / CachyOS
sudo pacman -S --needed python python-gobject gtk3 webkit2gtk-4.1 xdg-utils
```

```bash
# Ubuntu 24.04+ / Debian 13+
sudo apt install python3 python3-gi python3-gi-cairo \
  gir1.2-gtk-3.0 gir1.2-webkit2-4.1 xdg-utils
```

```bash
# Fedora (experimental)
sudo dnf install python3 python3-gobject gtk3 webkit2gtk4.1 xdg-utils
```

O `python-pywebview`/`python3-webview` **não** é necessário para o AppImage, pois o pywebview está incluído.

## Baixar

Baixe `Linux-Clean-Space-1.0.0-x86_64.AppImage` na release:

<https://github.com/mateusgg14/linux-clean-space/releases/tag/v1.0.0>

Ou pelo terminal:

```bash
wget https://github.com/mateusgg14/linux-clean-space/releases/download/v1.0.0/Linux-Clean-Space-1.0.0-x86_64.AppImage
```

## Dar permissão de execução

```bash
chmod +x Linux-Clean-Space-1.0.0-x86_64.AppImage
```

Pela interface gráfica: clique com o botão direito no arquivo → **Propriedades** → **Permissões** → marque **Permitir executar arquivo como programa**.

## Executar

```bash
./Linux-Clean-Space-1.0.0-x86_64.AppImage
```

Também é possível dar duplo clique no arquivo, dependendo do gerenciador de arquivos.

Para conferir a versão sem abrir a janela:

```bash
./Linux-Clean-Space-1.0.0-x86_64.AppImage --versao
```

Saída esperada:

```text
Linux Clean Space 1.0.0
```

## Se o AppImage não iniciar

**FUSE não instalado**

Alguns sistemas não têm o FUSE necessário para montar AppImages. Execute extraindo temporariamente:

```bash
APPIMAGE_EXTRACT_AND_RUN=1 ./Linux-Clean-Space-1.0.0-x86_64.AppImage
```

**Erro de importação do PyGObject ou WebKitGTK**

Instale as dependências nativas listadas acima e teste:

```bash
python3 -c "import gi; gi.require_version('WebKit2', '4.1'); from gi.repository import WebKit2; print('ok')"
```

**Biblioteca `libwebkit2gtk-4.1.so.0` ausente**

Confirme o pacote `gir1.2-webkit2-4.1` (Debian/Ubuntu) ou `webkit2gtk-4.1` (Arch/Fedora). O Linux Clean Space usa WebKitGTK 4.1, não 4.0 nem 6.0.

## Atualizar

O AppImage não possui atualização automática. Baixe o arquivo da nova versão, dê permissão de execução e use o novo arquivo. Você pode apagar o antigo depois de confirmar que o novo funciona.

Os dados do usuário em `~/.local/share/linux-clean-space` são preservados entre versões.

## Desinstalar

O AppImage não instala arquivos no sistema. Para removê-lo:

```bash
rm Linux-Clean-Space-1.0.0-x86_64.AppImage
```

Se quiser apagar também os dados locais do aplicativo:

```bash
rm -rf ~/.local/share/linux-clean-space
```

> Não use `--instalar` com o AppImage. O atalho criado por esse comando aponta para uma cópia local do código, não para o AppImage montado, e pode deixar de funcionar após fechar o arquivo. Execute o AppImage diretamente ou crie um atalho manual para o caminho do AppImage, se desejar.

## Verificar a integridade

Se você baixou o arquivo `SHA256SUMS` junto com a release:

```bash
sha256sum -c --ignore-missing SHA256SUMS
```

O comando deve mostrar `OK` para o AppImage baixado.
