# Testes e validação — Linux Clean Space 1.5.0

Este relatório registra o que foi realmente executado até a versão **1.5.0**
(em **28 de dezembro de 2026**) e preserva o histórico das versões anteriores.
Nenhum resultado abaixo foi inferido.

## Atualização v1.5.0 (2026-12-28)

- **Compilação (`py_compile`):** `src/main.py`, `src/armazenamento.py`, `src/helper.py` e `src/celular.py` — **OK**.
- **Suíte automatizada (`unittest`):** **179/179 testes passando** (localmente no CachyOS/Python 3.14 e no GitHub Actions em Python 3.10 e 3.12), cobrindo:
  - caminhos de exclusão, travas de segurança, detector de perfis/logins, lixeira e desfazer por lote;
  - modo `--dry-run`, pacotes/pastas protegidas, API HTTP e autenticação por token;
  - gerenciamento de celular Android via ADB (`src/celular.py`), formatação inteligente de IP Wi-Fi e lixeira com `.nomedia`;
  - detecção de idioma do sistema (`LC_ALL`/`LANG`) e traduções em PT, EN e ES;
  - aba `Histórico`, explorador `Pastas da Home` (com fixação), caches internos do app (preservando `config.json`), detecção de logo da distro e atualização nativa via AppImage / `pacman` com verificação de SHA-256.
- **Validação de sintaxe JS (`node --check`):** todos os blocos `<script>` embutidos validados sem erros.
- **Teste ponta a ponta no CachyOS (Arch Linux / KDE Plasma / Wayland):** validado código-fonte, pacote Arch (`makepkg`/`pacman`) e AppImage `1.5.0`.
- **Não testado em máquina real ainda:** instalação `.deb` em Ubuntu/Debian reais e execução no Fedora (previstos para validação nas próximas atualizações).

---

## Atualização v1.1.0 (2026-12-26)

- **Compilação (`py_compile`):** `src/main.py`, `src/armazenamento.py` e `src/helper.py` — **OK**.
- **Suíte automatizada (`unittest`):** **96/96 testes passando** (cobrindo formatação `KiB/MiB/GiB/TiB`, prevenção de colapso de coluna nas abas de pacotes, selo permanente `--dry-run`, esvaziamento seletivo da lixeira em simulação e real em `$HOME` temporário, parser UDisks2 NVMe/ATA, formatação de tempo ligado em dias/meses/anos, limpeza de cache de verificações por disco, verificação de versão/segundo plano e resolução de ícone Wayland + todos os tamanhos de ícone `16..512`).
- **Validação de sintaxe JS (`node --check`):** todo o JavaScript embutido em `src/armazenamento.py` validado sem erros de sintaxe.
- **Teste ponta a ponta no AppImage `1.1.0` (CachyOS / Wayland):** validado `--versao`, leitura ao vivo `/api/hd/disks`, `/api/hd/health` e `POST /api/hd/check-smart` via UDisks2 em SSD SATA e NVMe reais, além de testes visuais e interativos na sessão KDE Plasma / Wayland (incluindo pacote nativo `.pkg.tar.zst` com testes de superfície e bandeja do sistema).
- **Não testado neste ambiente:** instalação `.deb` em Ubuntu/Debian reais e execução no Fedora.

---

## Histórico — Preparação da 1.0.0 (2026-11-23)

## Ambiente de preparação

| Item | Valor |
|---|---|
| Distribuição | CachyOS (Arch Linux), x86_64 |
| Sessão gráfica | Wayland |
| Python | 3.14.10 |
| PyWebView | 6.2.1 |
| GTK | 3 |
| WebKitGTK | 4.1 |
| Ferramentas | `makepkg`, `fakeroot`, `ar`, `bsdtar`, `rsvg-convert`, `appstreamcli`, `desktop-file-validate` |
| Limitações do ambiente | sem `sudo`, sem `dpkg`/`apt`, sem Docker/Podman, sem máquina virtual, sem `pytest` |

Os testes usam apenas a biblioteca padrão (`unittest`).

## Testes automatizados

Comando:

```bash
python3 -m py_compile src/main.py src/armazenamento.py
python3 -m unittest discover -s tests -v
```

Resultado em 2026-11-23:

```text
Ran 28 tests in 0.914s

OK
```

Os testes redirecionam `HOME` para um diretório temporário antes de importar o
backend. Nenhum deles lê ou apaga arquivos reais do usuário.

A revisão de isolamento adicionou testes simulados para registro por UUID,
bloqueio de mídias flash, contagens verificadas/divergentes e falhas/cancelamento.
Nenhum teste executa `mkfs.ext4` ou altera uma partição real. A interface da
revisão ainda precisa de uma validação manual após a reconstrução dos pacotes.

### `tests/test_backend.py` — 19 testes

| Teste | O que verifica |
|---|---|
| `test_refuses_root_and_home_as_cleanup_target` | `ArquivosCat` recusa `/` e a pasta pessoal como alvo de limpeza. |
| `test_allows_private_tmp_with_age_and_owner_restriction` | `/tmp` é aceito somente com restrição de idade e dono. |
| `test_config_path_validator` | O validador de caminhos recusa `/`, `/usr/share`, caminhos relativos e `/etc/passwd`; aceita `~/Documentos`. |
| `test_to_bytes` | Conversão de tamanhos textuais (`KB`, `MB`, `GB`, incluindo vírgula decimal). |
| `test_fmt_bytes` | Formatação de bytes para exibição. |
| `test_dry_run_reports_size_without_deleting` | O modo simulação calcula o tamanho e não apaga o arquivo. |
| `test_real_cleanup_deletes_only_regenerable_test_file` | Uma limpeza real remove somente o arquivo de teste dentro de `$HOME` temporário. |
| `test_roundtrip_and_permissions` | Configuração grava/lê corretamente, com `config.json` em `0600` e a pasta em `0700`; valor inválido é ignorado. |
| `test_old_data_directory_is_not_used_for_new_data` | O diretório novo é `~/.local/share/linux-clean-space`, não o antigo `cachy-storage`. |
| `IsolationRegistryTests` e `IsolationFlowTests` | Registro por UUID, invalidação após reformatação, bloqueio de SSD/NVMe/cartão, sucesso verificado, falha de verificação, contagens divergentes, erro e cancelamento. |

### `tests/test_http.py` — 9 testes

| Teste | O que verifica |
|---|---|
| `test_page_requires_token` | `/` retorna 403 sem token e 200 com o token correto. |
| `test_invalid_token_and_host` | API sem token e requisição com `Host` estrangeiro retornam 403. |
| `test_health_and_version` | `/api/health` retorna versão `1.0.0` e o modo de simulação. |
| `test_categories_sizes_and_details` | Categorias, tamanho e detalhes da categoria `cache`; chave inexistente retorna 404. |
| `test_config_roundtrip` | `POST /api/config` grava 180 dias e `GET` devolve o mesmo valor. |
| `test_dry_run_clean_does_not_delete` | `POST /api/clean` em modo simulação não apaga o arquivo. |
| `test_post_rejects_foreign_origin` | `POST` com `Origin` externo retorna 403. |
| `test_real_cleanup_of_private_cache_only` | Uma limpeza real via HTTP remove apenas o cache de teste em `$HOME` temporário. |
| `test_install_and_uninstall_in_private_home` | `--instalar` cria launcher, `.desktop` e ícone; o launcher responde `Linux Clean Space 1.0.0`; `--desinstalar` remove os três. |

Os testes de HTTP iniciam processos reais de `src/main.py --no-browser` e leem a
URL/token de `instance.json`. As portas são aleatórias.

## Validação manual da interface

A aplicação foi aberta como janela nativa PyWebView/WebKitGTK no CachyOS. Foram
exercitadas, com dados de demonstração em um `HOME` temporário:

- tela **Visão geral**: discos, barra por tipo, recomendação, lixeira e
  histórico;
- **Liberar espaço agora**: prévia e confirmação em modo simulação;
- **Aplicativos instalados**: lista, busca e prévia de desinstalação;
- **Configurações**: limite de dias sem uso e persistência;
- **Verificação profunda**: escopo da pasta pessoal, opção de duplicados,
  progresso, resultado por pastas/tipos/duplicados/lixo e navegação;
- **Lixeira**: listagem e ações;
- **Integridade do disco**: leitura SMART, lista de discos e partições;
- ausência de erros no console do WebKit durante a navegação.

As capturas publicadas em `assets/screenshots/` foram geradas nessa sessão de
demonstração (`home.png`, `cleanup.png`, `scan.png`, `settings.png`). Elas não
mostram arquivos pessoais reais nem dados do `HOME` do mantenedor.

### Limpeza real

A única limpeza real executada fora dos testes automatizados foi feita em um
`HOME` temporário privado, com um arquivo de cache criado para esse fim. No
`HOME` real, as operações foram feitas em modo `--dry-run`. Nenhum documento,
foto, configuração pessoal ou arquivo de sistema foi apagado durante a
preparação.

### Instalação local

`--instalar` e `--desinstalar` foram executados em um `HOME` temporário. O
launcher criado respondeu `--versao`; a desinstalação removeu launcher, entrada
de menu, ícone e pasta de dados de teste. A instalação real no menu do usuário
não foi usada como teste destrutivo.

## Validação dos metadados

```bash
appstreamcli validate --no-net --pedantic \
  packaging/common/io.github.mateusgg14.linux-clean-space.metainfo.xml
desktop-file-validate packaging/common/linux-clean-space.desktop
```

Ambos passaram. O metainfo usa o ID
`io.github.mateusgg14.linux-clean-space` e o desktop usa
`linux-clean-space.desktop`.

## Artefatos

### Pacote `.deb`

Comando de geração:

```bash
bash packaging/debian/build-deb.sh
```

Artefato: `dist/linux-clean-space_1.0.0_all.deb`.

Validações executadas:

- `ar t` mostrou `debian-binary`, `control.tar.gz` e `data.tar.gz`;
- o controle foi extraído e conferido: `Package`, `Version: 1.0.0`,
  `Architecture: all`, `Installed-Size`, dependências e descrição;
- `md5sums` foi conferido contra os arquivos do payload;
- o payload não contém o diretório `DEBIAN/`;
- os arquivos em `/usr/share/linux-clean-space` foram extraídos e executados
  com `--versao`, respondendo `Linux Clean Space 1.0.0`;
- `.desktop`, metainfo, SVG e PNG estão nos caminhos esperados.

Não executado: instalação com `apt`/`dpkg -i` em Debian ou Ubuntu reais.

### AppImage

Comando de geração:

```bash
bash packaging/appimage/build-appimage.sh
```

Artefato: `dist/Linux-Clean-Space-1.0.0-x86_64.AppImage`.

Validações executadas:

- `--versao` respondeu `Linux Clean Space 1.0.0`;
- `--no-browser --keep-alive` abriu o servidor local;
- `/api/health` respondeu com versão `1.0.0` e `dry` correto;
- o `AppRun` exporta o `PYTHONPATH` do diretório `vendor` e usa o Python do
  sistema;
- as licenças das dependências vendorizadas foram preservadas.

Não executado: abertura da janela nativa a partir do AppImage.

### Pacote Arch

O pacote foi gerado em uma pasta de teste com `makepkg`, usando o tarball local
e um `source=` temporário. Artefato:
`linux-clean-space-1.0.0-1-any.pkg.tar.zst`.

Validações executadas:

- `bsdtar -tf` listou o launcher, os dois arquivos Python, o `.desktop`, o
  metainfo, os ícones, a licença e a documentação;
- o metainfo e o `.desktop` do pacote foram validados;
- o `--versao` do payload respondeu `Linux Clean Space 1.0.0`;
- o `PKGBUILD` final aponta para o tarball da release e tem o SHA-256
  preenchido.

Não executado: `pacman -U` (o ambiente não tem `sudo`).

## O que não foi testado

| Item | Motivo | Status |
|---|---|---|
| Instalação do `.deb` com `apt` em Ubuntu/Debian reais | Sem `sudo`, `dpkg` ou máquina virtual no ambiente | **Não testado** |
| Instalação do pacote Arch com `pacman -U` | Sem `sudo` | **Não testado** |
| Janela nativa a partir do AppImage | O AppImage foi validado sem GUI | **Não testado** |
| Fedora (AppImage ou código-fonte) | Sem ambiente Fedora | **Não testado / experimental** |
| Isolamento de blocos defeituosos | Operação destrutiva, formataria uma partição | **Não testado por segurança** |
| Escrita em snapshots Btrfs | O app é somente leitura nessa área | **Não aplicável** |
| SMART em vários modelos de disco | Só o hardware disponível foi consultado | **Cobertura parcial** |

Essas limitações aparecem também no README, nos guias de instalação e nas notas
da versão. Não trate um item "não testado" como aprovado.

## Como reproduzir

```bash
git clone https://github.com/mateusgg14/linux-clean-space.git
cd linux-clean-space

python3 -m py_compile src/main.py src/armazenamento.py
python3 -m unittest discover -s tests -v

appstreamcli validate --no-net --pedantic \
  packaging/common/io.github.mateusgg14.linux-clean-space.metainfo.xml
desktop-file-validate packaging/common/linux-clean-space.desktop
```

Para validar a interface sem depender dos seus dados:

```bash
mkdir -p /tmp/lcs-test-home
HOME=/tmp/lcs-test-home python3 src/main.py --dry-run
```

Use `--dry-run` em qualquer teste que possa chegar a uma limpeza. Para testar a
limpeza real, use um `HOME` temporário e crie apenas arquivos descartáveis.
