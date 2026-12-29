# Fedora (experimental)

> **Status:** o Linux Clean Space 1.5.0 **não foi testado no Fedora**. Não existe pacote RPM oficial nesta release. As instruções abaixo são experimentais e usam o AppImage ou o código-fonte com as bibliotecas nativas do Fedora. Se testar, [abra um relato de compatibilidade](https://github.com/mateusgg14/linux-clean-space/issues/new?template=distro_compatibility.md)!

## O que existe no Fedora

O Fedora fornece as bibliotecas nativas necessárias:

- `python3`
- `python3-gobject`
- `gtk3`
- `webkit2gtk4.1`

Porém, o **pywebview não está nos repositórios oficiais do Fedora** (verificado nas versões 43, 44, 45 e Rawhide durante a preparação). Por isso não há um `dnf install linux-clean-space` nem um RPM testado.

## Opção 1 — AppImage (experimental)

Instale as dependências nativas:

```bash
sudo dnf install python3 python3-gobject gtk3 webkit2gtk4.1 xdg-utils
```

Baixe o AppImage:

```bash
wget https://github.com/mateusgg14/linux-clean-space/releases/download/v1.5.0/Linux-Clean-Space-1.5.0-x86_64.AppImage
```

Dê permissão de execução e inicie:

```bash
chmod +x Linux-Clean-Space-1.5.0-x86_64.AppImage
./Linux-Clean-Space-1.5.0-x86_64.AppImage
```

O AppImage inclui o pywebview, mas usa o Python, o PyGObject, o GTK 3 e o WebKitGTK 4.1 do Fedora.

Se o FUSE não estiver disponível:

```bash
APPIMAGE_EXTRACT_AND_RUN=1 ./Linux-Clean-Space-1.5.0-x86_64.AppImage
```

## Opção 2 — código-fonte em um ambiente virtual (experimental)

Instale as dependências do sistema e o Git:

```bash
sudo dnf install python3 python3-gobject gtk3 webkit2gtk4.1 git
```

Clone o repositório e crie um ambiente virtual que enxerga o PyGObject do sistema:

```bash
git clone https://github.com/mateusgg14/linux-clean-space.git
cd linux-clean-space
python3 -m venv --system-site-packages .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install pywebview
```

Execute:

```bash
python src/main.py
```

Para sair do ambiente virtual depois:

```bash
deactivate
```

> O parâmetro `--system-site-packages` é importante: o PyGObject é fornecido pelo Fedora e não deve ser instalado pelo pip dentro do ambiente virtual.

## Opcionais

```bash
sudo dnf install flatpak smartmontools btrfs-progs polkit xdg-utils
```

- `flatpak` — aplicativos e runtimes Flatpak;
- `smartmontools` — leitura SMART e testes de disco;
- `btrfs-progs` — informações de Btrfs;
- `polkit` — autorização gráfica;
- `xdg-utils` — abrir pastas no gerenciador de arquivos.

Recursos específicos do Arch (pacman, `paccache`, pacotes órfãos) não existem no Fedora e simplesmente não aparecem na interface.

## Limitações e riscos

- Não há pacote RPM nem instalação via `dnf` nesta versão.
- O AppImage e o código-fonte não foram executados em Fedora durante a preparação.
- SELinux, versões de WebKitGTK e temas do Fedora podem alterar o comportamento da janela.
- O isolamento de blocos defeituosos formata uma partição. Não o teste em um disco com dados sem backup.
- Se você testar no Fedora, registre o resultado em uma issue com a versão do Fedora, o ambiente gráfico e as mensagens de erro.

## Remover

Para o AppImage, apague o arquivo:

```bash
rm Linux-Clean-Space-1.5.0-x86_64.AppImage
```

Para a instalação a partir do código-fonte, remova o diretório clonado e o ambiente virtual:

```bash
rm -rf linux-clean-space
```

Os dados do aplicativo ficam em `~/.local/share/linux-clean-space`. Remova essa pasta apenas se quiser apagar configurações e históricos:

```bash
rm -rf ~/.local/share/linux-clean-space
```
