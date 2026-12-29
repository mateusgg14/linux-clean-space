# Instalação no Debian e Ubuntu

Guia para instalar o **Linux Clean Space 1.5.0** em Debian 13 (Trixie) ou mais recente e Ubuntu 24.04 LTS ou mais recente.

> **Status de validação:** o pacote `.deb` desta versão foi gerado e inspecionado no CI (Ubuntu 24.04: controle, payload, permissões e `--versao`). A instalação com `apt` em máquina real ainda **não foi testada** — validação prevista para próximas atualizações. Se você testar no Debian ou Ubuntu, conte o resultado abrindo uma issue de compatibilidade!

## Requisitos

- Debian 13+ ou Ubuntu 24.04+ (64 bits).
- Python 3.10 ou mais recente.
- PyWebView 5.0 ou mais recente (`python3-webview`).
- PyGObject (`python3-gi`) e Cairo (`python3-gi-cairo`).
- GTK 3 (`gir1.2-gtk-3.0`) e WebKitGTK 4.1 (`gir1.2-webkit2-4.1`).
- Recomendados: `flatpak`, `smartmontools`, `btrfs-progs`, `polkitd` e `xdg-utils`.

O pacote declara essas dependências e o `apt` deve instalá-las automaticamente. O `python3-webview` está no repositório `universe` do Ubuntu.

## Baixar o pacote

Baixe `linux-clean-space_1.5.0_all.deb` na página de releases:

<https://github.com/mateusgg14/linux-clean-space/releases/tag/v1.5.0>

Ou pelo terminal:

```bash
wget https://github.com/mateusgg14/linux-clean-space/releases/download/v1.5.0/linux-clean-space_1.5.0_all.deb
```

## Instalar

```bash
sudo apt update
sudo apt install ./linux-clean-space_1.5.0_all.deb
```

Se o Ubuntu informar que `python3-webview` não foi encontrado, habilite o repositório `universe` e tente novamente:

```bash
sudo add-apt-repository universe
sudo apt update
sudo apt install ./linux-clean-space_1.5.0_all.deb
```

Para conferir o pacote antes de instalar:

```bash
dpkg-deb -I linux-clean-space_1.5.0_all.deb
dpkg-deb -c linux-clean-space_1.5.0_all.deb
```

## Executar

Pelo menu de aplicativos, procure por **Linux Clean Space**, ou pelo terminal:

```bash
linux-clean-space
```

Para conferir a versão instalada:

```bash
linux-clean-space --versao
```

A saída esperada é:

```text
Linux Clean Space 1.5.0
```

## Atualizar

Baixe o `.deb` da versão nova e instale por cima da anterior:

```bash
sudo apt install ./linux-clean-space_<nova-versao>_all.deb
```

O `apt` atualiza os arquivos do sistema e mantém os dados do usuário em `~/.local/share/linux-clean-space`.

## Desinstalar

```bash
sudo apt remove linux-clean-space
```

Isso remove o programa, o atalho e os ícones do sistema. Os dados locais do usuário **não** são removidos. Para apagá-los também (configurações, históricos e cache interno):

```bash
rm -rf ~/.local/share/linux-clean-space
```

> Atenção: o comando acima remove apenas os dados do Linux Clean Space. Ele não apaga documentos, fotos ou outros arquivos pessoais.

## Solução de problemas

**`E: Unable to locate package python3-webview`**
Habilite o `universe` no Ubuntu:

```bash
sudo add-apt-repository universe
sudo apt update
```

**Erro de dependência com WebKitGTK**
Confirme que o pacote `gir1.2-webkit2-4.1` está disponível e instalado:

```bash
apt-cache policy gir1.2-webkit2-4.1
sudo apt install gir1.2-webkit2-4.1
```

**A janela não abre**
Execute pelo terminal para ver a mensagem de erro:

```bash
linux-clean-space
```

Verifique se o PyWebView e o PyGObject estão disponíveis:

```bash
python3 -c "import webview, gi; gi.require_version('WebKit2', '4.1'); print('ok')"
```

**Instalação quebrada**
Corrija dependências pendentes e tente de novo:

```bash
sudo apt --fix-broken install
sudo apt install ./linux-clean-space_1.0.0_all.deb
```

## Instalar a partir do código-fonte (alternativa)

```bash
sudo apt install python3 python3-webview python3-gi python3-gi-cairo \
  gir1.2-gtk-3.0 gir1.2-webkit2-4.1 git
git clone https://github.com/mateusgg14/linux-clean-space.git
cd linux-clean-space
python3 src/main.py
```

Para criar um atalho no menu do usuário:

```bash
python3 src/main.py --instalar
```

Para remover esse atalho e a cópia local:

```bash
python3 src/main.py --desinstalar
```

Esse método não instala nada em `/usr`; ele usa o código clonado e cria o atalho em `~/.local`.
