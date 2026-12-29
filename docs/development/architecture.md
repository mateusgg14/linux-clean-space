# Arquitetura e segurança

Este documento descreve como o **Linux Clean Space (v1.5.0)** funciona por dentro.
Ele foi escrito a partir do código publicado e não descreve recursos que não
existem.

## Visão geral

O aplicativo é um único processo Python com três camadas:

```text
┌──────────────────────────────────────────────────────────────┐
│ src/main.py                                                  │
│ linha de comando · janela PyWebView/GTK · instância única    │
└──────────────────────────────┬───────────────────────────────┘
                               │ importa e inicia
┌──────────────────────────────▼───────────────────────────────┐
│ src/armazenamento.py                                         │
│                                                              │
│  ┌─────────────────────┐      ┌───────────────────────────┐  │
│  │ ThreadingHTTPServer │      │ Lógica de domínio          │  │
│  │ 127.0.0.1 + token   │◄────►│ discos, caches, apps,      │  │
│  │ Host/Origin/CSP     │      │ scan, lixeira, SMART       │  │
│  └──────────┬──────────┘      └───────────────────────────┘  │
│             │ HTML/CSS/JS embutido                          │
└─────────────┼────────────────────────────────────────────────┘
              │
┌─────────────▼──────────────┐
│ Janela WebKitGTK           │
│ (PyWebView, mesmo processo)│
└────────────────────────────┘
```

Não há servidor externo, banco de dados, Node.js, bundler ou framework web. A
interface é uma página HTML autocontida, gerada pelo backend, e o PyWebView abre
essa página numa janela nativa.

## Arquivos principais

| Arquivo | Responsabilidade |
|---|---|
| `src/main.py` | Argumentos de linha de comando, instância única, janela PyWebView, ícone Wayland/bandeja, escolha do backend GTK, encerramento do servidor. |
| `src/armazenamento.py` | Tokens, servidor HTTP (`127.0.0.1`), todas as rotas, regras de limpeza, verificação profunda, lixeira, histórico/auditoria, SMART via UDisks2/sysfs, Btrfs, auto-update (AppImage e `pacman`) com SHA-256, i18n (PT/EN/ES) e HTML/CSS/JS da interface. |
| `src/celular.py` | Integração opcional com celulares Android via ADB (USB e Wi-Fi/mDNS, sem root): visão geral, apps Usuário/Sistema, verificação profunda com duplicados e lixeira dedicada com `.nomedia`. |
| `src/helper.py` | Auxiliar privilegiado (Polkit) para operações opcionais que exigem root, como testes de superfície bloco a bloco. |
| `tests/` | Suíte `unittest` com 179 testes cobrindo backend, HTTP, segurança, celular, dependências, i18n, v1.3–v1.5 e atualização via `pacman`. |
| `packaging/common/` | Entrada de menu, policy Polkit e metainfo AppStream compartilhados pelos pacotes. |

O backend é deliberadamente um arquivo grande: a interface e o servidor são
servidos juntos, sem etapa de build. Isso simplifica o AppImage e o pacote
`.deb`, que instalam apenas dois arquivos Python.

## Inicialização

1. `main.py` lê os argumentos. `--versao`, `--instalar` e `--desinstalar` são
   tratados antes de qualquer servidor ou janela.
2. Sem esses comandos, o processo tenta adquirir `instance.lock` em
   `~/.local/share/linux-clean-space`. Se outra instância do mesmo usuário já
   estiver ativa, ele imprime a URL existente e, quando aplicável, grava um
   pedido de foco em `instance.json`. A instância original lê esse pedido e
   restaura a janela.
3. `_run_server()` monta as categorias de limpeza e as pastas do usuário, inicia
   o índice de ícones em segundo plano, abre um `ThreadingHTTPServer` em
   `127.0.0.1` (porta aleatória por padrão) e grava `instance.json` com PID, URL
   e horário.
4. O token da sessão é gerado com `secrets.token_urlsafe(16)` no início do
   processo. Ele aparece na URL (`/?t=...`) e é exigido nas chamadas de API.
5. `main.py` força `PYWEBVIEW_GUI=gtk` e abre a janela com a URL local. O
   `webview.start()` bloqueia até a janela fechar.
6. Ao sair, o servidor é encerrado e `instance.lock` é liberado. Com
   `--keep-alive`, o servidor continua ativo e o processo imprime a URL até
   receber `Ctrl+C`.

## Superfície HTTP

Todas as rotas são locais e internas à interface. Elas não formam uma API
pública estável.

### Leitura (`GET`)

| Rota | Conteúdo |
|---|---|
| `/` | Página HTML; exige `?t=TOKEN`. |
| `/logo.svg`, `/icon?n=...` | Logo e ícones de aplicativos. |
| `/api/ping` | Sinal de vida da janela; usado pelo vigilante. |
| `/api/health` | Versão e modo de simulação. |
| `/api/disks` | Discos e uso. |
| `/api/cats` | Categorias de limpeza, pastas e disco de cada uma. |
| `/api/size?key=...` | Tamanho de uma categoria ou pasta. |
| `/api/details?key=...` | Maiores itens de uma categoria ou pasta. |
| `/api/preview?key=...` | Prévia dos arquivos de uma categoria. |
| `/api/apps` | Pacotes pacman e aplicativos Flatpak. |
| `/api/config` | Configurações atuais. |
| `/api/history` | Resumo do histórico de limpezas. |
| `/api/usage` | Inicia/consulta a análise de uso por tipo. |
| `/api/hd/disks`, `/api/hd/status`, `/api/hd/parts` | Discos, SMART e partições. |
| `/api/hd/selftest`, `/api/hd/selftest/log` | Histórico e log de autotestes SMART. |
| `/api/hd/iso/status` | Estado do isolamento de blocos. |
| `/api/scan/status`, `/api/scan/result` | Progresso e resultado da verificação profunda. |
| `/api/trash/list` | Itens da lixeira. |
| `/api/btrfs?mount=...` | Informações de Btrfs/Snapper. |
| `/api/uninstall_preview?id=...` | Prévia de dependências de um pacote. |

### Escrita (`POST`)

| Rota | Ação |
|---|---|
| `/api/clean` | Executa a limpeza de uma categoria (ou simula, com `--dry-run`). |
| `/api/config` | Grava o limite de dias sem uso. |
| `/api/scan/start`, `/api/scan/cancel` | Inicia/cancela a verificação profunda. |
| `/api/scan/trash`, `/api/scan/open` | Move um resultado registrado para a lixeira ou abre a pasta. |
| `/api/trash/restore`, `/api/trash/empty` | Restaura ou esvazia a lixeira. |
| `/api/hd/start`, `/api/hd/cancel` | Teste de leitura do disco. |
| `/api/hd/iso/start`, `/api/hd/iso/cancel` | Isolamento destrutivo de blocos. |
| `/api/hd/selftest`, `/api/hd/selftest/log` | Inicia autoteste SMART e consulta o log. |
| `/api/snap/open`, `/api/snap/count` | Abre a ferramenta de snapshots ou conta snapshots. |
| `/api/uninstall` | Desinstala um aplicativo (com bloqueios de segurança). |
| `/api/open`, `/api/open-data` | Abre uma pasta do usuário ou a pasta de dados. |
| `/api/self-uninstall` | Remove a instalação local e encerra o aplicativo. |

## Segurança da interface local

A página é servida por HTTP em loopback, mas trata o navegador como não confiável.

- **Escuta restrita:** o socket é aberto em `127.0.0.1`, nunca em `0.0.0.0`.
- **Host:** toda requisição precisa ter `Host` igual a
  `127.0.0.1:<porta>` ou `localhost:<porta>`, usando a porta real do servidor.
  Isso bloqueia DNS rebinding.
- **Token:** a página `/` exige `?t=`; as APIs exigem o cabeçalho `X-Token`.
  A comparação usa `hmac.compare_digest`.
- **Origin:** requisições `POST` com `Origin` presente só são aceitas se ela for
  `http://127.0.0.1:<porta>` ou `http://localhost:<porta>`.
- **Corpo:** `Transfer-Encoding` é recusado; o corpo JSON é limitado a 1 MiB.
- **Cabeçalhos:** `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
  `Referrer-Policy: no-referrer`, COOP, CORP, Permissions Policy e CSP com nonce.
  A CSP só permite recursos locais; não há fontes, scripts ou imagens remotas.
- **Sem telemetria:** o aplicativo não faz requisições para a internet. As
  únicas chamadas externas são a comandos locais do sistema (`pacman`,
  `flatpak`, `smartctl`, `pkexec`, `xdg-open` etc.).
- **Token na URL:** a URL com token é gravada em `instance.json` (0600) e aparece
  no terminal com `--no-browser`. Não compartilhe essa URL enquanto o processo
  estiver aberto.

## Dados locais

```text
~/.local/share/linux-clean-space/
├── config.json            # limite de dias sem uso
├── limpezas.json          # histórico de limpezas (por sessão)
├── lixeira.json           # histórico de itens enviados à lixeira
├── smart-history.json     # histórico de autotestes
├── scan-history.json      # estimativas de duração por local
├── last-*.json            # último resultado de verificação por local
├── instance.json          # PID, URL e token da sessão
├── instance.lock          # trava de instância única
├── tmp/                   # arquivos temporários privados do app
├── linux-clean-space.svg  # ícone da janela
└── chromium/              # perfil do modo de compatibilidade legado
```

- A pasta é criada com `0700` e reafirmada a cada uso.
- Arquivos JSON são gravados com `0600`, de forma atômica: escreve em
  `.tmp`, aplica `fsync`, troca com `os.replace` e sincroniza o diretório.
- O diretório antigo `~/.local/share/cachy-storage` não é lido nem migrado. Ele
  só é removido pelo comando de desinstalação.
- Remover a pasta de dados restaura as configurações padrão.

## Modelo de limpeza

Cada categoria herda de `Cat` e implementa `tamanho()`, `detalhes()` e
`limpar()`. As categorias de arquivos usam `ArquivosCat`, que valida os caminhos
antes de varrer ou apagar:

- recusa `/`, a pasta pessoal inteira, caminhos relativos e prefixos de sistema
  (`/usr`, `/etc`, `/var`, `/opt`, `/boot`, `/bin`, `/sbin`, `/lib`, `/lib64`,
  entre outros);
- pode limitar a limpeza por idade (`/tmp`, mais de 3 dias) e por dono
  (`so_meus=True`);
- nunca segue links simbólicos ao apagar;
- categorias que exigem root usam `pkexec` e não recebem a senha do usuário.

O risco é declarado por categoria:

| Risco | Comportamento |
|---|---|
| `seguro` | Caches e temporários que o sistema/aplicativo recriam. |
| `confira` | Pacotes órfãos e runtimes Flatpak sem uso; nunca vêm marcados. |

O modo `--dry-run` percorre as mesmas funções, mas `limpar()` apenas soma
tamanhos e retorna sem remover. O teste automatizado cobre tanto a simulação
quanto uma limpeza real em uma pasta temporária privada.

## Verificação profunda

A verificação roda em uma thread separada e mantém estado em `SCAN`:

1. `scan_iniciar()` valida o escopo e inicia `_worker`.
2. O worker percorre a árvore com `os.scandir`, respeitando exclusões de outros
   pontos de montagem, da lixeira e de configurações.
3. Calcula pastas, tipos de arquivo, maiores arquivos, arquivos antigos e lixo
   provável (downloads incompletos, temporários, coredumps, `node_modules`
   antigos, dados de Flatpak removido). Pastas de jogos/Wine são ignoradas para
   não gerar sugestões falsas.
4. Com `dup=True`, agrupa por tamanho e compara hashes de conteúdo.
5. O resultado é gravado em `last-*.json`, o histórico de duração é atualizado e
   `RESULTADO`/`RESULT_PATHS` passam a apontar para os caminhos encontrados.

Ações sobre arquivos são limitadas ao resultado atual:

- `scan_abrir()` só abre pastas dentro da raiz verificada;
- `mover_para_lixeira()` só aceita caminhos registrados em `RESULT_PATHS`;
- o caminho precisa ter pelo menos três componentes e não pode estar em prefixo
  de sistema;
- a movimentação usa a lixeira XDG e grava um arquivo `.trashinfo`, permitindo
  restauração.

## Lixeira

O backend lê as lixeiras XDG do sistema e de discos montados. Restaurar exige
que o caminho original não esteja em prefixo de sistema, que o diretório pai
exista e que o usuário possa escrever nele. Esvaziar é definitivo e usa a mesma
trava de limpeza (`CLEAN_LOCK`) para não competir com outra operação.

## Integridade do disco

- `smartctl -a -j` fornece os dados SMART; o app não inventa atributos ausentes.
- Os testes de leitura abrem o dispositivo com `O_RDONLY`; não escrevem no
  disco.
- Autotestes SMART são iniciados pelo firmware do disco.
- O isolamento de blocos é a única operação destrutiva: ele procura setores
  defeituosos e formata a partição escolhida. A interface exige confirmação
  explícita e autorização administrativa.
- Btrfs/Snapper é somente leitura: o app conta snapshots e abre a ferramenta
  externa; não cria, apaga nem restaura snapshots.

## Aplicativos e proteção contra remoção

A lista combina pacotes do pacman e aplicativos Flatpak. O último uso é uma
estimativa baseada em datas de acesso e dados disponíveis; não é uma medição
exata.

Antes de desinstalar, o backend calcula dependências e recusa a operação se ela
atingir pacotes essenciais definidos no código (kernel, `systemd`, `pacman`,
drivers NVIDIA, Plasma, GRUB, bibliotecas básicas e outros). No modo de
simulação, nenhum comando de remoção é executado.

## Interface

O HTML, o CSS e o JavaScript são gerados por `pagina()` e servidos com nonce.
O estado da tela fica em um objeto JavaScript `S`; a comunicação usa `fetch`
com o cabeçalho `X-Token`. A interface não usa `localStorage` para dados
sensíveis e não carrega bibliotecas externas.

## Concorrência e ciclo de vida

- O servidor usa `ThreadingHTTPServer`; cada requisição roda em uma thread.
- Limpezas, desinstalações e esvaziamento da lixeira compartilham
  `CLEAN_LOCK`, garantindo uma operação por vez.
- Scan, teste de disco e isolamento têm estados próprios e podem ser cancelados.
- O encerramento normal para o servidor e libera a trava. O `vigia` legado não é
  usado no modo nativo; o fechamento da janela encerra o processo, exceto com
  `--keep-alive`.
- Se uma operação crítica estiver em andamento, o fechamento da janela tenta
  mostrar um aviso; o fechamento não é bloqueado.

## Empacotamento e dependências nativas

O código é Python puro, mas a janela depende de componentes nativos:

- Python 3.10+;
- PyWebView 5.0+;
- PyGObject, GTK 3 e WebKitGTK 4.1.

O `.deb` e o pacote Arch usam o Python e as bibliotecas da distribuição. O
AppImage inclui o código e o pywebview, mas continua usando o Python, PyGObject,
GTK e WebKitGTK do sistema. Essa escolha evita empacotar um runtime Python
completo e mantém o AppImage relativamente pequeno, ao custo de não ser
totalmente autocontido.

## Limitações de projeto

- O backend e a interface vivem no mesmo arquivo; isso facilita a distribuição,
  mas aumenta o arquivo e exige cuidado ao editar o JavaScript embutido.
- O histórico de limpezas é por sessão (boot), não um registro permanente.
- A estimativa de último uso de aplicativos é aproximada.
- SMART e Btrfs dependem de ferramentas e hardware específicos.
- O isolamento de blocos é destrutivo por natureza e não pode ser tornado
  "seguro"; por isso é separado e cercado de avisos.
