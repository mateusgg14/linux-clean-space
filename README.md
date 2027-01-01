<p align="center">
  <img src="assets/icons/linux-clean-space-128.png" width="96" height="96" alt="Ícone do Linux Clean Space">
</p>

<h1 align="center">Linux Clean Space</h1>

<p align="center">
  <strong>Gerenciador de armazenamento e limpeza segura para Linux.</strong><br>
  Veja o que ocupa espaço, limpe apenas arquivos recriáveis e cuide da saúde do seu disco.
</p>

<p align="center">
  <a href="https://github.com/mateusgg14/linux-clean-space/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/mateusgg14/linux-clean-space/actions/workflows/ci.yml/badge.svg"></a>
  <a href="https://github.com/mateusgg14/linux-clean-space/releases"><img alt="Release" src="https://img.shields.io/github/v/release/mateusgg14/linux-clean-space?label=release&color=blue"></a>
  <a href="LICENSE"><img alt="Licença" src="https://img.shields.io/badge/licença-MIT-green.svg"></a>
  <img alt="Plataforma" src="https://img.shields.io/badge/plataforma-Linux-orange.svg">
  <img alt="Feito com IA" src="https://img.shields.io/badge/feito%20com-IA-purple.svg">
</p>

<p align="center">🤖 <strong>Feito com IA</strong> — desenvolvido com auxílio de inteligência artificial, com direção, escolhas e testes de Mateus Bastos Santos e Rian Santos Terra Carlete.</p>

<p align="center">🇧🇷 <strong>Português</strong> &nbsp;|&nbsp; <a href="README.en.md">🇺🇸 English</a> &nbsp;|&nbsp; <a href="README.es.md">🇪🇸 Español</a></p>

<p align="center">
  <a href="#recursos">Recursos</a> ·
  <a href="#segurança-por-padrão">Segurança</a> ·
  <a href="#instalação">Instalação</a> ·
  <a href="#uso-rápido">Uso rápido</a> ·
  <a href="#compatibilidade-e-validação-desta-versão">Compatibilidade</a> ·
  <a href="SECURITY.md">Política de segurança</a>
</p>

![Visão geral do Linux Clean Space](assets/screenshots/home.png)

## O que é

> **Aviso de compatibilidade:** todas as versões lançadas até aqui (`1.3.0`, `1.4.0`, `1.4.1`, `1.4.2`, `1.5.0`, `1.6.0` e `1.6.1`) foram **testadas apenas no CachyOS (Arch Linux)**. O suporte e os pacotes para **Debian, Ubuntu, Fedora** e outras distribuições ainda **não foram testados em máquina real** e estão previstos para validação nas próximas atualizações.

O **Linux Clean Space** reúne, em uma janela nativa, as ferramentas que você precisa para entender e cuidar do armazenamento do seu computador:

- quanto espaço cada disco, pasta e aplicativo ocupa;
- quais caches e arquivos temporários podem ser removidos com segurança;
- quais arquivos são grandes, antigos ou duplicados;
- como está a saúde do HD/SSD e o que a lixeira ainda guarda.

A interface é local, executada dentro de uma janela PyWebView/WebKitGTK. Nenhum dado pessoal ou telemetria é enviado para a internet — as únicas conexões externas são consultas pontuais à API oficial do GitHub (ao verificar/baixar atualizações e componentes opcionais, sempre com verificação SHA-256) e busca opcional de capa de jogo na Steam/Itch.io apenas quando não há capa local nos caches da Steam/Heroic (gerenciável em *Configurações › Limpeza e dados*). Nenhum documento pessoal é apagado automaticamente.

## Recursos

### Visão geral do armazenamento
Uso por disco, divisão por tipo (aplicativos, Flatpak, temporários, pastas pessoais), espaço livre e recomendações de limpeza segura.

### Limpeza segura
Categorias separadas por risco, com prévia dos arquivos e confirmação antes de remover:

- cache de aplicativos (com proteção automática de perfis/logins), miniaturas e arquivos temporários antigos;
- caches de npm, Steam (inclusive em discos secundários), NVIDIA, Cargo, Gradle, Go e Bun;
- downloads incompletos parados há mais de 24h (movidos para a Lixeira);
- versões antigas de pacotes do pacman (as duas mais recentes são mantidas);
- logs do `journald` acima de 200 MB, coredumps e runtimes Flatpak sem uso;
- cache de aplicativos Flatpak (dados deixados por apps Flatpak desinstalados aparecem na verificação profunda);
- categorias extras em *Confira antes*: pacotes órfãos, kernels antigos (mantendo o atual e um reserva), snapshots antigos do Snapper e imagens paradas de Docker/Podman (volumes nunca são tocados).

Categorias que exigem revisão (como pacotes órfãos) aparecem separadas e nunca são selecionadas sozinhas. O modo `--dry-run` simula toda a limpeza sem apagar nada.

![Confirmação de limpeza](assets/screenshots/cleanup.png)

### Aplicativos instalados
Lista pacotes do pacman, aplicativos Flatpak, aplicativos instalados manualmente, uma aba dedicada de **Jogos** (jogos instalados na Steam — tanto **Steam Nativo** quanto **Steam Proton** — com capa, tamanho real incluindo prefixo e shaders, proteção e remoção segura para a Lixeira) e uma aba de **Dependências de jogos** (Proton-GE e runners da Steam, Bottles, Heroic e Lutris, além de prefixos Steam `compatdata` com nome real, capa e status) com nome, versão, tamanho, origem e último uso estimado. Suporta seleção múltipla em lote, mostra as dependências que serão removidas, permite optar (desmarcado por padrão) por mover dados/runners para a Lixeira e bloqueia pacotes essenciais do sistema (kernel, systemd, drivers, ambiente gráfico etc.).

### Verificação profunda
Analisa a pasta pessoal ou um disco inteiro em busca de:

- arquivos grandes e arquivos antigos;
- duplicados por conteúdo;
- uso por tipo de arquivo e por pasta;
- lixo provável (downloads incompletos, temporários esquecidos, dados de apps Flatpak já removidos).

Durante a análise, exibe as **maiores pastas em tempo real** com barras proporcionais, contadores ao vivo e salva **resultado parcial ao cancelar**. O resultado é apenas leitura — com botão **`Nova verificação`** em destaque e **`Apagar cache`** para limpar resultados salvos. Quando você escolhe um item, o app pode movê-lo para a lixeira ou abrir a pasta — sempre com confirmação.

![Resultado da verificação profunda](assets/screenshots/scan.png)

### Lixeira e integridade do disco
Lista, restaura e esvazia a lixeira do sistema e de outros discos montados. A área de integridade lê o SMART, faz teste de leitura de superfície e permite iniciar autotestes do disco. O isolamento de blocos defeituosos é uma operação avançada e destrutiva, com avisos explícitos.

### Configurações e dados locais
Topo compacto com logo da distro e pílulas clicáveis de status (`Sistema OK`, `Aplicativo OK`, `Discos OK`, `Atualizado`), seletor de **Idioma** (com detecção automática do idioma do sistema na primeira abertura) e **Tema** (*Escuro*, *Claro* ou *Sistema*), além de **5 abas organizadas**: *Geral* (segundo plano, dias sem uso e dados), *Proteções* (itens protegidos, pacotes e pastas ignoradas), *Dependências*, *Limpeza e dados* (separando *Limpeza rápida do PC*, *Dados e caches do aplicativo* e *Desinstalar*) e *Sobre*.

![Configurações](assets/screenshots/settings.png)

### Deixar tudo funcionando (Órbita 3D)
Dentro de **Configurações › Dependências**, uma órbita 3D interativa mostra de relance o estado das 11 peças essenciais e opcionais do sistema (auxiliar privilegiado, Polkit, SMART, UDisks2, `lsblk`, `journald`, ADB, Flatpak, `paccache`, Btrfs e `e2fsprogs`). Passe o mouse para pausar, clique em qualquer esfera para ver o detalhe e instale o que faltar diretamente da release oficial com verificação de **SHA-256**.

![Deixar tudo funcionando em Órbita 3D](assets/screenshots/orbit.png)

### Interface e experiência

- **Tema Claro, Escuro e Sistema** em toda a interface, com busca global rápida compacta (`Buscar Ctrl+K`), barra lateral recolhível (`Ctrl+B`) com logo do Tux, divisórias entre grupos e ícone próprio para *Verificação profunda*, além de animações suaves que respeitam a preferência de movimento reduzido do sistema.
- **Configurações redesenhadas:** topo compacto com detecção aprimorada da logo da distro e pílulas clicáveis de status (`Sistema OK`, `Aplicativo OK`, `Discos OK`, `Atualizado`), **5 abas equilibradas** (*Geral*, *Proteções*, *Dependências*, *Limpeza e dados*, *Sobre*) e órbita 3D interativa para verificar e instalar componentes opcionais do sistema.
- **Aba dedicada `Histórico`:** promovida para a barra lateral com contador de limpezas, gráfico de barras, filtro por texto, *Exportar auditoria (.md)*, *Limpar histórico* e *Desfazer lote*.
- **Limpeza rápida, `Projetos` e `Pastas da Home` na Visão geral:** faixa direta **Limpeza rápida do PC** com tooltip `?`, explorador **Pastas da Home** (incluindo ocultas como `.minecraft`, `.gemini`, `Jogos`), gerenciador **Projetos (Antigravity & Dev)** com alertas de Git e limpeza de build (`node_modules`, `target/`, `.venv`, `build/`, `dist/`), nova categoria **Caches de ferramentas de IA** e pastas pessoais separadas dos caches limpáveis no Mosaico.
- **Motor auxiliar em Rust (`lcs-scan`):** binário leve opcional (zero dependências externas, embutido no AppImage) que acelera em paralelo *Pastas da Home*, *Projetos*, pré-aquecimento da *Visão geral* e hash SHA-256 de duplicados — com fallback automático para Python.
- **Aplicativos instalados renovados:** tela única limpa, checkboxes maiores (`28px`), animação do ícone voando para a pílula inferior e detalhes em acordeão (1 por vez).
- **Idiomas:** português, inglês e espanhol — detecta automaticamente o idioma do sistema na primeira abertura (`LC_ALL`/`LANG`) e pode ser trocado na hora nas Configurações.
- **Seletor de discos** em cartões (SSD/HD/NVMe, modelo, espaço livre e total), unidades binárias padronizadas (`KiB/MiB/GiB/TiB`) com capacidade nominal entre parênteses e gráfico de uso com legenda clicável.
- **Limpeza acima da dobra:** ação principal visível sem rolar, divisão em **Arquivos pesados** (`≥ 100 MiB`) e **Arquivos mais leves** (`< 100 MiB`), alternador **Mosaico / Lista** e selo permanente quando o modo simulação (`--dry-run`) está ativo.
- **Lixeira segura:** nada pré-marcado ao abrir, busca/ordenação e separação explícita entre **Restaurar selecionados**, **Esvaziar selecionados** e **Esvaziar tudo**. Categorias de usuário vão para a lixeira; categorias de sistema apagam de vez e são rotuladas como tal.
- **Integridade do disco ao vivo:** leitura SMART sem privilégios elevados via **UDisks2** (SATA e NVMe) com fallback **sysfs/hwmon**, mostradores visuais graduados (temperatura, tempo ligado, vida útil NVMe), grade quadrada no Teste de superfície, resultados salvos por disco com botão **Apagar cache** e tempo de uso em dias, meses e anos.
- **Celular (Android via ADB, sem root):** seção **Dispositivos › Celular** com conexão USB ou Wi-Fi (descoberta mDNS, pareamento 1ª vez, formatação inteligente de IP sem pontos como `19216815038421` ou `50:38421` e tutorial *Como conectar?*), gráfico donut multicolorido, barras de armazenamento/bateria, atualização automática ao desbloquear e 4 abas (*Visão geral*, *Aplicativos* Usuário/Sistema, *Verificação profunda* com duplicados e *Lixeira do celular* com `.nomedia` e esvaziamento rápido em lote).
- **Aplicativos instalados manualmente:** detecção de apps em `~/.local/share/applications`, selos de origem, botão **Abrir** e remoção segura para a Lixeira com prévia.
- **Segundo plano e atualizações:** opção **Manter ativo em segundo plano** na bandeja do sistema (`AyatanaAppIndicator3`), botão `GitHub ↗` e verificação periódica (a cada 30 minutos) de novas releases do repositório.
- **Desinstalação com prévia:** antes de remover um app, mostra quais dependências exclusivas saem junto, quais ficam e permite optar (desmarcado por padrão) por mover também os dados, caches e runners do aplicativo para a Lixeira.
- **Dependências de jogos (Proton-GE, Wine, Vulkan, lib32):** aba dedicada em *Aplicativos instalados* com seleção múltipla em lote, botão **Selecionar sem uso**, detecção de **prefixos Steam `compatdata` órfãos** e detecção automática de Proton-GE e runners opcionais (Steam, Bottles, Heroic, Lutris) com origem, uso real por launcher, versões antigas/duplicadas e downloads incompletos.
- **Downloads incompletos e Itens protegidos:** categoria na Visão geral para downloads parados há mais de 24h (indo para a Lixeira) e modal **Protegidos** na Visão geral e em Configurações para gerenciar proteções em um clique.
- **Busca e filtros avançados** na lista unificada de aplicativos (incluindo tokens como `tamanho:>100mb` e `estado:orfao`) e filtros recolhidos atrás do botão **Filtros**.

## Segurança por padrão

- **Nada pessoal é apagado automaticamente.** Caches e temporários são recriáveis; documentos, fotos, configurações e arquivos do sistema ficam fora das categorias de limpeza.
- **Confirmação e relatório pré-limpeza.** Toda limpeza mostra a lista, o destino (*Lixeira* ou *Definitivo*), o espaço estimado e permite exportar um relatório `.md` antes de agir.
- **Lixeira restaurável (PC e celular).** Arquivos do usuário vão para a lixeira (com desfazer por lote no histórico e `.nomedia` na lixeira do celular) e podem ser restaurados com um clique.
- **Modo simulação no mesmo nível de limpar.** O botão **Simular** fica ao lado de **Limpar agora** (e no modal de confirmação), e abrir com `--dry-run` exibe um selo amarelo permanente em todas as telas sem apagar nada.
- **Categorias de risco separadas e pacotes essenciais protegidos.** Pacotes órfãos e runtimes sem uso exigem revisão; kernel, systemd, pacman, drivers NVIDIA, Plasma e GRUB são bloqueados.
- **Auditoria local e atualizações verificadas.** Registro local consultável/exportável do que foi limpo e verificação de **SHA-256** antes de aplicar atualizações do AppImage.
- **Testado automaticamente.** **293 testes automatizados** (`unittest`) cobrem caminhos de exclusão, detector de perfil, lixeira, desfazer por lote, `--dry-run`, bloqueio de pacotes/pastas protegidas, motor Rust (`lcs-scan`), projetos, caches do aplicativo, pastas da Home, API HTTP, idioma/traduções e navegação da interface — sempre em `HOME` isolado.
- **Local e sem telemetria.** Servidor HTTP apenas em `127.0.0.1` com token por sessão, validação de `Host`/`Origin` e permissões privadas (`0700`/`0600`). As únicas requisições externas são consultas oficiais ao GitHub para verificar atualizações ou baixar componentes solicitados pelo usuário (sem rastreamento).

![Modo simulação (--dry-run) no Linux Clean Space](assets/screenshots/dry-run.png)

## Instalação

Escolha o formato adequado para sua distribuição. Os arquivos abaixo são os nomes exatos publicados na release `v1.6.1`.

| Sistema | Arquivo | Guia |
|---|---|---|
| Arch Linux / CachyOS | `PKGBUILD` | [Arch Linux](docs/installation/arch.md) |
| Ubuntu 24.04+ / Debian 13+ | `linux-clean-space_1.6.1_all.deb` | [Debian e Ubuntu](docs/installation/debian_ubuntu.md) |
| Qualquer Linux com GTK 3 + WebKitGTK 4.1 | `Linux-Clean-Space-1.6.1-x86_64.AppImage` | [AppImage](docs/installation/appimage.md) |
| Fedora | AppImage ou código-fonte (experimental) | [Fedora](docs/installation/fedora.md) |

### Arch Linux / CachyOS

```bash
sudo pacman -S --needed base-devel
mkdir -p linux-clean-space-build && cd linux-clean-space-build
curl -LO https://github.com/mateusgg14/linux-clean-space/releases/latest/download/PKGBUILD
curl -LO https://github.com/mateusgg14/linux-clean-space/releases/latest/download/linux-clean-space.install
makepkg -si
linux-clean-space
```

### Ubuntu / Debian

```bash
sudo apt update
sudo apt install ./linux-clean-space_1.6.1_all.deb
linux-clean-space
```

O pacote usa `python3-webview` da distribuição (Ubuntu 24.04 e Debian 13 já o incluem). Se o repositório `universe` estiver desativado no Ubuntu, habilite-o antes com `sudo add-apt-repository universe`.

### AppImage

```bash
chmod +x Linux-Clean-Space-1.6.1-x86_64.AppImage
./Linux-Clean-Space-1.6.1-x86_64.AppImage
```

O AppImage inclui o código do aplicativo e o pywebview, mas usa o Python, PyGObject, GTK 3 e WebKitGTK 4.1 do sistema. Veja os pacotes necessários no [guia do AppImage](docs/installation/appimage.md).

### A partir do código-fonte

```bash
git clone https://github.com/mateusgg14/linux-clean-space.git
cd linux-clean-space
python3 src/main.py
```

Dependências por distribuição:

```bash
# Arch / CachyOS
sudo pacman -S --needed python python-pywebview python-gobject gtk3 webkit2gtk-4.1

# Ubuntu / Debian
sudo apt install python3 python3-webview python3-gi python3-gi-cairo \
  gir1.2-gtk-3.0 gir1.2-webkit2-4.1

# Fedora (pywebview não está nos repositórios oficiais; veja o guia)
sudo dnf install python3 python3-gobject gtk3 webkit2gtk4.1
```

Para criar um atalho no menu de aplicativos do seu usuário:

```bash
python3 src/main.py --instalar
```

Para removê-lo depois:

```bash
python3 src/main.py --desinstalar
```

## Uso rápido

1. Abra o aplicativo pelo menu ou pelo comando `linux-clean-space`.
2. Na **Visão geral**, confira o espaço usado e clique em **Marcar o que é seguro**.
3. Revise as categorias (use **Ver dentro ›** ou **Simular** se quiser testar antes) e clique em **Limpar agora**.
4. Use **Verificação profunda** para encontrar arquivos grandes, antigos, duplicados ou lixo provável.
5. Use **Lixeira** para restaurar ou esvaziar itens (ou **Desfazer lote** no Histórico).
6. Use **Integridade do disco** para consultar o SMART ao vivo e testar a superfície do disco.
7. Use **Celular (Android)** para analisar e limpar um smartphone via ADB (USB ou Wi-Fi) e **Configurações › Dependências** para conferir os componentes do sistema.

O manual completo está em [docs/usage/manual.md](docs/usage/manual.md).

## Requisitos

- Linux (o código é Python puro; os pacotes desta release foram gerados para `x86_64`).
- Python 3.10 ou mais recente.
- PyWebView 5.0 ou mais recente.
- PyGObject, GTK 3 e WebKitGTK 4.1.
- Opcionais: `pacman`/`paccache`, `flatpak`, `smartmontools`, `btrfs-progs`, `snapper`, `polkit`, `xdg-utils`, `adb` (`android-tools`, para a seção Celular) e `libayatana-appindicator` (para o ícone na bandeja em segundo plano).

## Compatibilidade e validação desta versão

| Ambiente | Status |
|---|---|
| CachyOS (Arch), código-fonte + janela nativa | **Testado** (293 testes automatizados) |
| AppImage (CachyOS / KDE Plasma / Wayland) | **Testado** (janela nativa, ícone Wayland, bandeja e SMART ao vivo) |
| Pacote Arch (`1.6.1` e anteriores) | **Testado no CachyOS** (gerado e instalado com `makepkg` / `pacman`) |
| Pacote `.deb` (Debian / Ubuntu) | Gerado e inspecionado no CI (Ubuntu 24.04); **não testado** em máquina real (previsto para próximas atualizações) |
| Ubuntu / Debian reais | **Não testado** — validação prevista para as próximas atualizações |
| Fedora | **Experimental / não testado** — previsto para as próximas atualizações |

**Histórico de testes por versão:** `1.3.0`, `1.4.0`, `1.4.1`, `1.4.2`, `1.5.0`, `1.6.0` e `1.6.1` foram testadas apenas no **CachyOS (Arch)**; Debian, Ubuntu e outras distros ainda não foram testadas em uso real.

> **Testou no Ubuntu, Debian, Fedora ou outra distro?** [Abra um relato de compatibilidade](https://github.com/mateusgg14/linux-clean-space/issues/new?template=distro_compatibility.md) para ajudar a validar o suporte!

Essas limitações estão detalhadas nos guias de instalação e no [relatório de testes](docs/development/testing.md).

## Desenvolvimento e testes

```bash
python3 -m py_compile src/main.py src/armazenamento.py src/helper.py src/celular.py
python3 -m unittest discover -s tests -v
```

A suíte cobre caminhos de limpeza, bloqueios de segurança, API HTTP, autenticação, configuração, instalação e desinstalação em um `HOME` temporário. Nenhum teste usa os dados reais do usuário.

- [Arquitetura e segurança](docs/development/architecture.md)
- [Testes e limitações](docs/development/testing.md)
- [Empacotamento](packaging/README.md)
- [Notas da versão 1.6.1](docs/release-notes/v1.6.1.md)
- [Notas da versão 1.6.0](docs/release-notes/v1.6.0.md)
- [Notas da versão 1.5.0](docs/release-notes/v1.5.0.md)
- [Notas da versão 1.4.2](docs/release-notes/v1.4.2.md)
- [Notas da versão 1.4.1](docs/release-notes/v1.4.1.md)
- [Notas da versão 1.4.0](docs/release-notes/v1.4.0.md)
- [Notas da versão 1.3.0](docs/release-notes/v1.3.0.md)
- [Notas da versão 1.2.0](docs/release-notes/v1.2.0.md)
- [Notas da versão 1.1.0](docs/release-notes/v1.1.0.md)
- [Notas da versão 1.0.0](docs/release-notes/v1.0.0.md)

## Estrutura do repositório

```text
src/                  Backend Python e entrada PyWebView
assets/icons/         Ícone e logotipo
assets/screenshots/   Capturas reais da interface
docs/installation/    Guias por distribuição
docs/usage/           Manual do usuário
docs/development/     Arquitetura e testes
docs/release-notes/   Notas de lançamento
packaging/            Arch, Debian, AppImage e metadados comuns
tests/                Testes automatizados
```

## Limitações conhecidas

- Recursos específicos de Arch (pacman, `paccache`, órfãos) ficam indisponíveis em outras distribuições; a interface se adapta ao que existe no sistema.
- SMART depende do disco, da controladora e do `smartmontools`; alguns dispositivos não expõem todos os atributos.
- O isolamento de blocos defeituosos **formata uma partição** e deve ser usado somente como último recurso, com backup.
- O AppImage depende das bibliotecas nativas do sistema e não funciona em ambientes sem GTK 3/WebKitGTK 4.1.
- A atualização dentro do app (com verificação SHA-256, renomeação do arquivo e sincronização automática do atalho) funciona para o formato **AppImage**; em pacotes nativos (Arch/`.deb`), o app abre a página oficial da release para atualizar pelo gerenciador de pacotes.

## Contribuição

Contribuições, relatos de bugs e sugestões são bem-vindos. Leia [CONTRIBUTING.md](CONTRIBUTING.md) antes de abrir um pull request.

## Licença

Distribuído sob a licença MIT. Consulte [LICENSE](LICENSE).

Avisos de dependências de terceiros: [packaging/THIRD_PARTY_NOTICES.md](packaging/THIRD_PARTY_NOTICES.md).

---

Desenvolvido por **Mateus Bastos Santos** e **Rian Santos Terra Carlete**, com auxílio de inteligência artificial no desenvolvimento, revisão de código, testes e documentação.
