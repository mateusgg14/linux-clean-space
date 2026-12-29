# Empacotamento

Esta pasta contém os arquivos usados para gerar os pacotes oficiais do
**Linux Clean Space 1.5.0**. Os artefatos finais são gravados em `dist/`, que não
é versionado.

## Estrutura

```text
packaging/
├── arch/
│   ├── PKGBUILD                       # receita do Arch Linux/CachyOS
│   └── linux-clean-space.install      # hooks pós-instalação/remoção
├── common/
│   ├── linux-clean-space.desktop      # entrada de menu validada
│   └── io.github.mateusgg14.linux-clean-space.metainfo.xml
├── debian/
│   ├── build-deb.sh                   # gera o .deb sem dpkg-deb
│   └── changelog                      # changelog Debian
├── appimage/
│   └── build-appimage.sh              # gera o AppImage
└── THIRD_PARTY_NOTICES.md
```

Os nomes publicados na release `v1.5.0` são:

```text
linux-clean-space-1.5.0-1-any.pkg.tar.zst
linux-clean-space_1.5.0_all.deb
Linux-Clean-Space-1.5.0-x86_64.AppImage
linux-clean-space-1.5.0.tar.gz
SHA256SUMS
PKGBUILD
linux-clean-space.install
```

## Dependências de compilação

- **Debian/Ubuntu:** `ar`, `tar`, `gzip`, `install`, `find`, `xargs`,
  `md5sum`. O script não precisa de `dpkg-deb` nem de `fakeroot`.
- **AppImage:** `python3`, `python3-venv`, `curl` e `tar`. O script baixa o
  `appimagetool` na primeira execução. Se o FUSE não estiver disponível, ele
  tenta extrair e executar a ferramenta automaticamente.
- **Arch:** `base-devel` (`makepkg`, `fakeroot`) e acesso à rede para baixar o
  tarball de fontes da release.

## Debian e Ubuntu

A partir da raiz do repositório:

```bash
bash packaging/debian/build-deb.sh
```

Saída:

```text
dist/linux-clean-space_1.5.0_all.deb
```

O script monta a árvore em `build/debian/root`, instala o código em
`/usr/share/linux-clean-space`, cria o launcher `/usr/bin/linux-clean-space`,
o `.desktop`, o ícone, o metainfo e a documentação. O pacote é
`Architecture: all` porque o aplicativo é Python puro e usa as dependências do
sistema:

```text
python3 (>= 3.10), python3-webview (>= 5.0), python3-gi,
gir1.2-gtk-3.0, gir1.2-webkit2-4.1, util-linux
```

`e2fsprogs` e `policykit-1`/`polkitd` são recomendados para o recurso opcional
e destrutivo de isolamento de blocos defeituosos (`mkfs.ext4`, `dumpe2fs` e `pkexec`).

Para inspecionar sem instalar:

```bash
dpkg-deb -I dist/linux-clean-space_1.5.0_all.deb
dpkg-deb -c dist/linux-clean-space_1.5.0_all.deb
```

Se o host não tiver `dpkg-deb`, use `ar t` e `tar -tzf` nos membros do arquivo.

## AppImage

```bash
bash packaging/appimage/build-appimage.sh
```

Saída:

```text
dist/Linux-Clean-Space-1.5.0-x86_64.AppImage
```

O script:

- copia `src/` e os metadados para um `AppDir`;
- cria um ambiente virtual temporário e instala `pywebview==6.2.1` com
  `pip --target` em `usr/share/linux-clean-space/vendor`;
- remove `RECORD`/`INSTALLER` e preserva as licenças das dependências;
- usa um `AppRun` que exporta `PYTHONPATH` para o diretório vendor e executa o
  Python do sistema;
- gera o AppImage com `appimagetool --no-appstream`.

O AppImage **não** inclui Python, PyGObject, GTK 3 nem WebKitGTK 4.1. Essas
bibliotecas precisam existir no sistema. Para testar sem interface gráfica:

```bash
./dist/Linux-Clean-Space-1.5.0-x86_64.AppImage --versao
```

## Arch Linux e CachyOS

O `PKGBUILD` baixa o tarball publicado em:

```text
https://github.com/mateusgg14/linux-clean-space/releases/download/v1.5.0/linux-clean-space-1.5.0.tar.gz
```

Por isso o checksum só pode ser preenchido depois que o tarball final existir.
O fluxo de release é:

1. Gerar `dist/linux-clean-space-1.5.0.tar.gz` sem `packaging/arch/` (para não
   criar dependência circular entre o tarball e o checksum do PKGBUILD).
2. Calcular o SHA-256:

   ```bash
   sha256sum dist/linux-clean-space-1.5.0.tar.gz
   ```

3. Substituir `sha256sums=('SKIP')` pelo valor em `packaging/arch/PKGBUILD`.
4. Publicar o tarball e só então compilar o pacote com `makepkg`.

Para compilar a partir da release:

```bash
mkdir -p ~/linux-clean-space-arch
cd ~/linux-clean-space-arch
curl -LO https://github.com/mateusgg14/linux-clean-space/releases/download/v1.5.0/PKGBUILD
curl -LO https://github.com/mateusgg14/linux-clean-space/releases/download/v1.5.0/linux-clean-space.install
makepkg -si
```

O pacote resultante é `linux-clean-space-1.5.0-1-any.pkg.tar.zst`.

Para testar o PKGBUILD antes de publicar, crie o tarball localmente, copie
`PKGBUILD` e `linux-clean-space.install` para uma pasta de teste, ajuste
temporariamente `source=` para o caminho local e rode `makepkg`. Não publique
essa cópia alterada.

## Metadados e validação

Valide os arquivos comuns antes de gerar os pacotes:

```bash
appstreamcli validate --no-net \
  packaging/common/io.github.mateusgg14.linux-clean-space.metainfo.xml
desktop-file-validate packaging/common/linux-clean-space.desktop
```

Depois de gerar cada pacote, confira:

- o launcher responde `--versao` com `Linux Clean Space 1.5.0`;
- o `.desktop` e o metainfo estão nos caminhos esperados;
- os ícones SVG e PNG existem;
- os arquivos de documentação e a licença estão incluídos;
- o payload não contém `DEBIAN/` dentro dos dados (no `.deb`);
- o AppImage executa `--versao` e inicia o servidor com `--no-browser`;
- o pacote Arch contém os mesmos arquivos e passa em
  `pacman -Qlp`/`bsdtar -tf`.

## Limitações desta preparação

- O `.deb` foi gerado e inspecionado, mas não instalado com `apt` no ambiente de
  preparação.
- O pacote Arch foi gerado e teve o payload validado, mas não foi instalado com
  `pacman -U` (o ambiente não tem `sudo`).
- O AppImage foi executado com `--versao` e com o servidor local; a janela
  nativa a partir do AppImage não foi testada.
- Não há pacote RPM. O suporte a Fedora é experimental e está descrito em
  [`docs/installation/fedora.md`](../docs/installation/fedora.md).
