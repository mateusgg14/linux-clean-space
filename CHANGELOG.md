# Changelog

All notable changes to Linux Clean Space are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/).

> **Compatibilidade das versões (`1.3.0` – `1.5.0`):**
> - **Testado:** CachyOS (Arch Linux).
> - **Não testado (previsto para próximas atualizações):** Debian, Ubuntu, Fedora e demais distribuições (o pacote `.deb` é apenas gerado e inspecionado no CI, sem execução em máquina real).

## [Unreleased]

- **Atualização nativa via `pacman`:** suporte a atualização dentro do aplicativo para instalações Arch/CachyOS (`/usr/share/linux-clean-space`) com verificação SHA-256, compilação via `makepkg` e instalação via `pkexec pacman -U`.
- **Modais de atualização:** timeout de 12s + botão Cancelar na verificação e exibição das novidades da release em ambos os modais.
- **Compatibilidade:** testado no **CachyOS (Arch)**; Debian, Ubuntu e demais distros ainda **não testados** (previstos para próximas atualizações).

## [1.4.2] - 2026-12-28

**Compatibilidade:** testado no **CachyOS (Arch)**; Debian, Ubuntu e demais distros **não testados** (previstos para próximas atualizações).

Detecção automática do idioma do sistema na primeira abertura, cobertura de 100% das traduções em Inglês e Espanhol, correção de `<code>` inline nos modais e documentação/capturas atualizadas com a Órbita 3D (*Deixar tudo funcionando*).

### Added

- **Detecção automática do idioma do sistema (`_idioma_sistema`):** na primeira abertura (sem idioma salvo em `config.json`), detecta `LC_ALL`/`LC_MESSAGES`/`LANG` (`pt*` → PT, `es*` → ES, demais idiomas → EN), preservando sempre a escolha manual posterior.
- **Testes de idioma e cobertura de tradução (`tests/test_i18n_locale.py`):** valida detecção de locale e garante que categorias e modais principais tenham tradução em EN e ES (**169 testes automatizados**).
- **Capturas localizadas da Órbita 3D (`orbit.png`)** adicionadas em PT, EN e ES e apresentadas nos três READMEs.

### Fixed

- **Cobertura completa de tradução EN/ES:** traduzidos todos os 115 blocos de texto restantes em modais de Boas-vindas, Confirmar limpeza, desinstalação de apps/Proton-GE, Verificação profunda, Lixeira, Integridade do disco, Celular (Android), Órbita 3D e todas as categorias/descrições de limpeza, além da correção de pontuação (`and , part`).
- **`<code>` inline nos modais:** separado `.modal code` (`display: inline`) de `.code` (`display: block`), corrigindo `--dry-run` e nomes de arquivos dentro de frases.
- **Capturas do README em EN/ES:** removida a sobreposição do modal de boas-vindas em `home.png` e localizados os nomes dos discos de demonstração por idioma.

## [1.4.1] - 2026-12-27

**Compatibilidade:** testado no **CachyOS (Arch)**; Debian, Ubuntu e demais distros **não testados** (previstos para próximas atualizações).

Painel de atualização redesenhado e formatado por idioma, verificação de atualizações mais rápida (IPv4-first + ETag), formatação inteligente de IP Wi-Fi sem pontos no Celular (Android) e Integridade do disco mais limpa e sem pisca-pisca ao trocar de disco.

### Added

- **Formatação inteligente de IP Wi-Fi no Celular (Android):** `interpretar_endereco_wifi()` em `src/celular.py` e `phoneParseAddr()` na interface aceitam números corridos sem pontos (ex.: `19216815038421`), espaços/vírgulas ou atalho `host:porta` usando a sub-rede local do PC como pista, com chips clicáveis ao vivo abaixo do campo.
- **166 testes automatizados** (`unittest`), incluindo `test_interpretar_endereco_wifi`.

### Changed

- **Painel de atualização (`updateModal`):** novo cabeçalho com ícone do app, pílula `vAtual → vNova`, data, selo `✓ SHA-256 verificado` e notas em Markdown formatadas e filtradas automaticamente para o idioma ativo (PT/EN/ES).
- **Checagem de atualizações mais rápida:** conexão IPv4-first (timeout 4s), cache condicional via `ETag` (`304 Not Modified`) e suporte a `SHA256SUMS` e `SHA256SUMS.txt`.
- **Integridade do disco simplificada e sem piscar:** card SMART ao vivo permanece sempre visível no topo, cache de resultados salvos por disco (`savedByDev`) ao alternar unidades, remoção do menu *Mais opções ▾*, unificação de *Atualizar SMART* + histórico e *Leitura detalhada (`smartctl`)* dentro de *Mais detalhes técnicos ▾* abrindo automaticamente ao concluir.

## [1.4.0] - 2026-12-27

**Compatibilidade:** testado no **CachyOS (Arch)**; Debian, Ubuntu e demais distros **não testados** (previstos para próximas atualizações).

Configurações redesenhadas com pílulas de status e 4 abas equilibradas, tema Claro/Escuro/Sistema polido, busca global (`Ctrl+K`), órbita 3D "Deixar tudo funcionando", mostradores visuais na Integridade do disco e Celular, seleção múltipla em Aplicativos, detecção de prefixos Steam `compatdata` órfãos, Duplicados redesenhados e atualização automática completa do AppImage.

### Added

- **Tela "Deixar tudo funcionando" em Órbita 3D:** visualização interativa de dependências essenciais e opcionais do sistema como esferas 3D orbitando o Tux (com profundidade real, pausa ao passar o mouse, painel de detalhe e instalação guiada com verificação SHA-256).
- **Tema Claro, Escuro e Sistema:** suporte completo a tema claro (`html.lcs-light`), escuro e automático do sistema, com cards elevados, alto contraste em todos os controles e palco espacial escuro preservado na órbita 3D.
- **Busca global rápida (`Ctrl+K`):** atalho e botão na barra lateral para pular direto para qualquer tela, ação ou aplicativo instalado.
- **Mostradores visuais na Integridade do disco e no Celular:** barras graduadas de temperatura (faixas NVMe vs SATA/HD), tempo ligado, vida útil restante NVMe, badges de setores/autoteste, gráfico donut multicolorido e barras de armazenamento/bateria no Celular.
- **Seleção múltipla em Aplicativos instalados e Dependências de jogos:** checkboxes por linha com barra fixa de remoção em lote e botão **Selecionar sem uso** para runners/Protons ociosos.
- **Detecção de prefixos Steam `compatdata` órfãos:** identifica pastas de prefixo de jogos já desinstalados da Steam e permite movê-las com segurança para a Lixeira.
- **Botão flutuante `↓` em modais longos** para rolar rapidamente até o fim de listas extensas.
- **165 testes automatizados** (`unittest`), incluindo `test_deps.py`, `test_settings_topo.py` e `test_manual_remocao.py`.

### Changed

- **Configurações redesenhadas:** topo compacto com logo da distro e pílulas clicáveis (`Sistema OK`, `Aplicativo OK`, `Discos OK`, `Atualizado`), card de Idioma + Tema em 2 linhas limpas sem quebra vertical, e consolidação de 6 para **4 abas equilibradas** (*Geral*, *Proteções*, *Deixar tudo funcionando*, *Manutenção & Sobre*) com busca compacta ao lado.
- **Duplicados redesenhados:** layout em linhas horizontais limpas (com colapso acima de 3 cópias) e proteção automática contra seleção de prefixos Proton/Wine, `umu` e `SteamLinuxRuntime`.
- **Teste de superfície:** grade de blocos ajustada para quadrados proporcionais (`13×13 px`).
- **Celular (Android via ADB):** esvaziamento da lixeira em lote único rápido no ADB com indicador de carregamento, e revalidação automática de tela bloqueada ao executar ações.
- **Atualização automática do AppImage:** ao aplicar uma nova release, o AppImage é renomeado para o novo nome de arquivo e os atalhos `.desktop` e `autostart` têm `Exec=` sincronizados automaticamente.
- **Tradução PT / EN / ES completa** revisada para todas as telas e pílulas novas.

## [1.3.0] - 2026-12-27

**Compatibilidade:** testado no **CachyOS (Arch)**; Debian, Ubuntu e demais distros **não testados** (previstos para próximas atualizações).

Dependências de jogos (com Proton-GE, runners e uso real por launcher), remoção opcional de dados/runners ao desinstalar, Downloads incompletos na Visão geral, segurança reforçada com detector de perfil, auditoria exportável, desfazer por lote, monitoramento leve em segundo plano e atualizações verificadas por SHA-256.

### Added

- **Aba Dependências de jogos (em Aplicativos instalados):** agrupa Proton, Wine, DXVK, VKD3D, Vulkan, `lib32-*`, Gamescope, MangoHud, e detecta automaticamente **Proton-GE e runners opcionais** (Steam `compatibilitytools.d`, Bottles, Heroic e Lutris — nativo e Flatpak), com:
  - selo de origem sempre visível (`Steam`, `Bottles`, `Heroic`, `Lutris`);
  - detecção real de uso lendo `config.vdf` / `appmanifest_*.acf` (Steam), `bottle.yml` (Bottles), `config.json` / `GamesConfig` (Heroic) e `games/*.yml` (Lutris);
  - marcação de versões mais antigas, duplicadas e **downloads incompletos**;
  - subfiltro rápido (*Tudo*, *Protons e runners*, *Bibliotecas e sistema*) e remoção segura para a Lixeira com botão *Abrir pasta*.
- **Remoção opcional de dados, caches e runners na desinstalação:** ao desinstalar qualquer app Flatpak (`~/.var/app/<id>`) ou pacman (`~/.config`, `~/.local/share`, `~/.cache`), um card destacado no topo do modal permite optar (desmarcado por padrão) por mover os dados/runners junto para a **Lixeira**, atualizando o espaço liberado ao vivo.
- **Categoria `Downloads incompletos` na Visão geral:** detecta arquivos parciais/interrompidos há mais de 24h em `~/Downloads` e nas pastas de runners/launchers, sempre movidos para a Lixeira.
- **Gerenciador de Itens protegidos:** botão **Protegidos (N)** na Visão geral e em Configurações abrindo um modal unificado para listar e remover proteções de caches/pastas, aplicativos e pacotes em um clique.
- **Segurança na limpeza e confiança (Etapa 3):** detector de perfil de aplicativo (login/extensões protegidos por padrão, exigindo confirmação explícita), botão **Proteger** por item, pulo automático de apps abertos, tela amigável antes do pedido de senha do sistema, categorias extras de kernels antigos, snapshots, Docker/Podman e Bun, e comparação de duplicados lado a lado.
- **Relatório pré-limpeza e auditoria local exportáveis:** exportação em Markdown (`.md`) com diálogo nativo de salvar (`kdialog`/`zenity`) antes de limpar e no card redesenhado de **Histórico e auditoria local**, além de **Desfazer lote** com rastreio exato por item.
- **Botão Simular no mesmo nível de Limpar agora** e tela de boas-vindas explicando as travas de segurança.
- **Monitoramento leve em segundo plano + notificações:** interruptor principal e controles de análises automáticas, notificações (cooldown anti-spam de 24h), limite de disco e autostart `--background`, além do botão **Verificar atualizações** com ícone na barra lateral e verificação de **SHA-256** antes de aplicar atualizações.
- **Templates de Issue e PR** (`.github/ISSUE_TEMPLATE/`, `.github/pull_request_template.md`) e CI rodando em `push` para `main` e `preparar-release`.
- **152 testes automatizados** (`unittest`), cobrindo caminhos de exclusão, detector de perfil, desfazer limpeza, auditoria, SHA-256 e navegação.

### Changed

- **Modal de esvaziar lixeira:** simplificado para uma confirmação direta e clara (sem exigir digitação nem segurar botão), mantendo a proteção no backend.
- **Botão `Remover` / `Desinstalar`:** contraste vermelho aprimorado para diferenciar claramente itens removíveis dos bloqueados (`Necessário`).
- **Histórico e auditoria local:** visual mais dinâmico e intuitivo, com botão **Ver lista ▾** posicionado ao lado de **Recolher ▴** no rodapé.
- **Aproveitamento em tela cheia:** largura útil ampliada para preencher melhor monitores largos, e botão **Atualizar** adicionado em *O que você quer limpar?*.
- **Proteção padrão do cache do Spicetify** (`~/.cache/spicetify`) adicionada às exclusões do cache de aplicativos.

## [1.2.0] - 2026-12-26

Gerenciamento de celular Android via ADB, aplicativos instalados manualmente com remoção segura para a Lixeira, e refinamento visual das telas de Integridade do disco, Verificação profunda e Configurações.

### Added

- **Seção Celular (Android via ADB, sem root):** novo módulo `src/celular.py` com suporte a USB, Wi-Fi, descoberta automática mDNS (`adb mdns services`), pareamento 1ª vez (`adb pair`), tutorial passo a passo *Como conectar?*, aviso amarelo condicional quando o celular está bloqueado, e 4 abas (*Visão geral*, *Aplicativos* Usuário/Sistema, *Verificação profunda* cancelável com duplicados via `md5sum` no aparelho e *Lixeira do celular* com `.nomedia` e restauração com reindexação na Galeria).
- **Aplicativos instalados manualmente:** detecção de apps em `~/.local/share/applications` (fora do pacman/Flatpak), selos de origem, botão **Abrir**, fechamento assistido quando o app está em execução e remoção segura para a Lixeira com prévia e proteções.
- **Configurações › Proteções pessoais:** botão **Opções prontas ▾** com chips clicáveis para pacotes instalados reais e pastas existentes na `$HOME` (`GET /api/config/presets`).
- **Testes automatizados ampliados para 117 testes** (`unittest`), incluindo carga e navegação real do JS embutido no Node (`test_frontend_load.py`, `test_apps_navegacao.py`), aplicativos manuais e módulo de celular (`test_celular.py`).

### Changed

- **Integridade do disco:** removida a duplicação de métricas, dados técnicos recolhidos em *Mais detalhes técnicos ▾*, ações secundárias no menu *Mais opções ▾*, tooltips `?`, card unificado de Teste de superfície, ocultação do card SMART redundante quando já há verificação salva e modo histórico somente leitura ao clicar em *Ver resultado ›*.
- **Verificação profunda:** tela inicial reorganizada em passos com cards amigáveis de local, contagem de exclusões e resumo visual do que a análise encontra.
- **Aplicativos:** cabeçalho e organização do modo Avançado refinados.

## [1.1.0] - 2026-12-26

Redesign incremental focado em legibilidade, confiança nos números e segurança nas ações destrutivas.

### Added

- Selo permanente de modo simulação (`--dry-run`) fixo no topo de todas as telas e dentro dos modais de confirmação (PT/EN/ES).
- Padronização de unidades binárias (`B`, `KiB`, `MiB`, `GiB`, `TiB`, base 1024) em todo o backend e interface, exibindo a capacidade nominal decimal entre parênteses nos detalhes do disco (ex.: `476,9 GiB (512 GB)`).
- Esvaziamento seletivo da Lixeira (`POST /api/trash/empty` com `ids`), barra fixa inferior com contagem/tamanho dos itens selecionados e ações distintas: *Restaurar selecionados*, *Esvaziar selecionados* e *Esvaziar tudo*.
- Categorias clicáveis no gráfico da Visão geral com explicação clara de cada número (incluindo *Outros* e *Suas pastas*) e divisão dos cartões do mosaico em **Arquivos pesados** e **Arquivos mais leves** (com abas `Todos | Pesados | Mais leves`).
- Leitura ao vivo de saúde SMART e sensores de disco sem privilégio via **UDisks2** (SATA e NVMe) + fallback **sysfs/hwmon** (`GET /api/hd/health`, `POST /api/hd/check-smart`), persistência por disco com botão vermelho **Apagar cache** (`POST /api/hd/clear-cache`) e formatação de tempo ligado em dias, meses e anos.
- Configurações: 3 botões rápidos na seção *Desinstalar* (*Apagar cache do sistema*, *Apagar temporários do sistema*, *Apagar cache e temporários*, todos com confirmação e suporte a `--dry-run`), interruptor **Manter ativo em segundo plano** com ícone na bandeja do sistema (**AyatanaAppIndicator3** / **AppIndicator3**) e barra de salvar exibida apenas quando houver alterações.
- Botão **GitHub ↗** acima de *Configurações* e verificação automática de novas releases a cada 30 minutos (`GET /api/update/check`, `POST /api/update/apply`) com botão de atualização na barra lateral e aviso para reiniciar após aplicar.
- Conjunto completo de ícones PNG (`16, 32, 48, 64, 128, 256, 512 px`) e registro automático de ícone Wayland (`NoDisplay=true`) para eliminar o ícone genérico "W" ao executar do código-fonte ou AppImage.

### Changed

- Corrigido o layout das abas **Dependências**, **Pacotes** e **Flatpak**, garantindo a célula de ícone na 1ª coluna para eliminar o truncamento de nomes e selos cortados.
- Corrigidos os ícones SVG sem contorno (`fill="none" stroke="currentColor"`) e a sobreposição de caixinha/inicial atrás de ícones de aplicativos carregados (via listeners compatíveis com CSP).
- **Verificação profunda:** adicionado botão **Selecionar tudo** em todas as abas selecionáveis (incluindo *Lixo provável*), preservando a proteção da última cópia de duplicados.
- **Barra lateral:** no modo recolhido, o logotipo oculta para manter o botão de recolher/expandir na mesma altura.
- **Visão geral:** bloco do pinguim removido, ação principal acima da dobra, botão *Marcar o que é seguro* em azul e cartões compactos com botão *Ver dentro ›* separado.
- **Lixeira:** nada pré-marcado por padrão, ordenação por maior tamanho, busca, caminho completo oculto até expandir e breadcrumb unificado (`Sistema › Lixeira`).
- **Integridade do disco:** dados SMART exibidos primeiro sem banner vermelho de erro; isolamento de blocos defeituosos recolhido em *Zona de perigo*.
- Traduções **EN** e **ES** ampliadas para cobrir toda a interface v1.1.0; créditos atualizados em *Sobre*.
- Suíte automatizada expandida para **96 testes** cobrindo todas as mudanças acima.

## [1.0.0] - 2026-11-23

First official release under the **Linux Clean Space** name.

### Added

- Native PyWebView/WebKitGTK window with a local, token-protected HTTP
  interface that listens only on `127.0.0.1`.
- Storage overview with per-disk usage and a breakdown by applications,
  Flatpak, temporary files, personal folders and other data.
- Safe cleanup categories with previews, confirmation and a `--dry-run` mode:
  application cache, thumbnails, old files in `/tmp`, npm, Steam shader,
  NVIDIA shader, Cargo, Gradle and Go caches, Flatpak app cache, coredumps,
  old pacman package versions and journal logs above 200 MB.
- Risk-separated categories: orphan packages and unused Flatpak runtimes are
  never selected automatically.
- Installed application list for pacman packages and Flatpak apps, with size,
  version, estimated last use and a protected-package policy for uninstalls.
- Deep scan of the home folder or a disk: largest folders and files, old files,
  usage by file type, content-based duplicates and likely junk.
- Read-only file actions from scan results: open the containing folder or move a
  registered result to the system trash after confirmation.
- Trash view with restore and empty operations for the system trash and mounted
  disks.
- Disk health area with SMART data, read-only surface tests, disk self-tests and
  an explicitly destructive bad-block isolation operation.
- Bad-block isolation history tied to the new ext4 filesystem UUID, with clear
  verification status and warnings when detected and mapped block counts differ.
- Btrfs/Snapper summary with snapshot count and dates.
- Settings for the unused-application threshold (30, 60, 90, 180 or 365 days),
  plus a data-folder shortcut and self-uninstall.
- Self-install command (`--instalar`) that creates a per-user launcher, desktop
  entry and icon; `--desinstalar` removes them.
- Single-instance handling with focus forwarding through `instance.json`.
- Automatic shutdown when the window closes, disabled by `--keep-alive`; shutdown
  is postponed while a scan or disk operation is running.
- Packaging for Arch Linux/CachyOS (`PKGBUILD`), Debian/Ubuntu (`.deb` build
  script) and a portable AppImage, plus shared desktop and AppStream metadata.
- Automated test suite with 28 tests covering path safety, cleanup, the HTTP
  API, authentication, configuration, self-install, uninstall and simulated
  bad-block isolation flows.
- Portuguese and English READMEs, installation guides, user manual,
  architecture notes, testing report and third-party notices.

### Changed

- Rebranded the application, data directory, temporary paths, launcher, desktop
  entry, icon and metadata from ClearSpace/cachy-storage to Linux Clean Space.
- The application data directory is now
  `~/.local/share/linux-clean-space`, created with `0700` permissions; internal
  JSON files are written atomically with `0600` permissions.
- The former cachy-storage launcher, desktop entry and data directory are only
  referenced during uninstall cleanup; no user data is migrated or rewritten.
- The Python runtime requirement is now PyWebView 5.0 or newer. PyGObject,
  GTK 3 and WebKitGTK 4.1 are expected from the distribution.
- Scan polling loads a result even when the scan finishes before the first poll.
- The GTK backend is selected explicitly (`PYWEBVIEW_GUI=gtk`) to avoid Qt
  probing in KDE sessions.
- Documentation now lists the exact release filenames and matches the generated
  artifacts.

### Fixed

- Bad-block isolation is restricted to mechanical hard drives; SSD, NVMe and
  removable flash media are rejected because filesystem bad-block mapping is not
  an appropriate repair mechanism for those devices.
- A failed `dumpe2fs` verification is no longer reported as if no bad blocks were
  found, and an isolation is not remembered as verified unless both counts match.
- Fast deep scans could finish before the first status poll and leave the result
  screen empty.
- The close guard reported an operation in progress after a scan had already
  finished.
- Uninstall removed the correct Linux Clean Space data directory and cleaned the
  legacy paths only when present.
- Self-install paths, icon names and desktop entries now use the Linux Clean
  Space identity consistently.

### Security

- Every request validates the `Host` header against the actual loopback port.
- The HTML page requires the per-session token in the query string; API calls
  require the `X-Token` header, compared in constant time.
- POST requests with a foreign `Origin` are rejected.
- Responses set a nonce-based Content Security Policy, `X-Frame-Options: DENY`,
  `X-Content-Type-Options: nosniff`, a restrictive referrer policy and a
  permissions policy. No external network resources are loaded.
- Cleanup paths reject `/`, the home directory, system prefixes and invalid
  configuration paths. Temporary-file cleanup in `/tmp` is limited to the
  current user and files older than three days.
- Essential system packages are blocked from uninstallation.

### Known limitations

- Arch-specific features (pacman, `paccache`, orphan packages) are unavailable
  on other distributions.
- SMART attributes depend on the disk, controller and `smartmontools`; some
  devices expose only part of the data.
- Bad-block isolation formats a partition and must be used only as a last
  resort, with a backup. It is intended only for mechanical hard drives; it does
  not repair the physical disk and a failing drive should be replaced.
- The AppImage bundles the application and pywebview but relies on the system
  Python, PyGObject, GTK 3 and WebKitGTK 4.1.
- There is no automatic updater.
- Installation with `apt` and `pacman`, native AppImage GUI startup and Fedora
  were not executed in the preparation environment. See
  [`docs/development/testing.md`](docs/development/testing.md).

[1.0.0]: https://github.com/mateusgg14/linux-clean-space/releases/tag/v1.0.0
