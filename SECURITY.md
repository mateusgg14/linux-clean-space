# Política de Segurança / Security Policy

🇧🇷 **Português** · [🇺🇸 English](#english)

---

## Português

### Versões suportadas

Apenas a versão mais recente da série atual recebe correções de segurança.

| Versão | Suporte |
| --- | --- |
| `1.6.x` | ✅ Suportada |
| `< 1.6.0` | ❌ Atualize para a versão mais recente |

### Garantias de segurança do projeto

- **Local e sem telemetria:** o servidor HTTP local escuta apenas em `127.0.0.1`, exige token aleatório por sessão (`X-Token`), valida cabeçalhos `Host`/`Origin` e aplica `Content-Security-Policy` restritiva. As únicas conexões externas opcionais são consultas à API oficial do GitHub (atualizações e componentes opcionais, sempre com verificação SHA-256) e busca opcional de capa de jogo na Steam/Itch.io apenas quando não há capa local nos caches da Steam/Heroic.
- **Permissões privadas:** dados locais em `~/.local/share/linux-clean-space` são criados com permissão `0700`/`0600`.
- **Nenhuma exclusão silenciosa:** pastas pessoais nunca são apagadas automaticamente; toda limpeza exige confirmação prévia e o modo `--dry-run` (e o botão **Simular**) permite testar tudo sem apagar nada.
- **Pacotes essenciais protegidos:** kernel, `systemd`, `pacman`, drivers de vídeo, ambiente gráfico e bootloader são bloqueados contra remoção.
- **Atualizações verificadas por SHA-256:** downloads de atualização (AppImage / PKGBUILD) e componentes opcionais oficiais são validados contra `SHA256SUMS.txt` antes de aplicar.
- **Android sem root:** a seção Celular (ADB) opera estritamente no armazenamento interno do usuário (`/sdcard`) e nunca toca na partição de sistema.

### Como reportar uma vulnerabilidade

Se você encontrar um problema de segurança (por exemplo, fuga de caminho, escalonamento indevido de privilégio, bypass de token/Origin ou exclusão fora do escopo seguro):

1. **Não** abra uma issue pública com detalhes exploráveis.
2. Use a aba **Security → Advisories → Report a vulnerability** no repositório do GitHub (`mateusgg14/linux-clean-space`), se habilitada, ou abra uma issue discreta pedindo contato privado com os mantenedores.
3. Inclua passos para reproduzir, versão do aplicativo (`linux-clean-space --versao`) e ambiente/distribuição.

---

## English

### Supported versions

Only the latest release receives security fixes.

| Version | Supported |
| --- | --- |
| `1.6.x` | ✅ Supported |
| `< 1.6.0` | ❌ Please upgrade to the latest release |

### Security guarantees

- **Local-only, zero telemetry:** the local HTTP server binds exclusively to `127.0.0.1`, requires a per-session random token (`X-Token`), validates `Host`/`Origin`, and enforces a strict `Content-Security-Policy`. Optional external requests are strictly limited to the official GitHub API (updates and optional components, always SHA-256 verified) and optional Steam/Itch.io game cover art fallback only when no local cover exists in Steam/Heroic caches.
- **Private permissions:** local data in `~/.local/share/linux-clean-space` uses `0700`/`0600` permissions.
- **No silent deletion:** personal folders are never deleted automatically; every cleanup requires explicit confirmation, and `--dry-run` (plus the **Simulate** button) lets you test without touching any file.
- **Essential packages protected:** kernel, `systemd`, `pacman`, graphics drivers, desktop environment, and bootloader are blocked from removal.
- **SHA-256 verified updates:** official release updates (AppImage / PKGBUILD) and optional components are verified against `SHA256SUMS.txt` before being applied.
- **Rootless Android support:** the Phone (ADB) section only touches user internal storage (`/sdcard`) and never modifies system partitions.

### Reporting a vulnerability

If you discover a security vulnerability (e.g., path traversal, privilege escalation, token/Origin bypass, or unsafe deletion):

1. Please **do not** disclose exploit details in a public issue.
2. Report it via **Security → Advisories → Report a vulnerability** on GitHub (`mateusgg14/linux-clean-space`), or open a minimal issue requesting private contact with the maintainers.
3. Include reproduction steps, app version (`linux-clean-space --versao`), and your Linux distribution.
