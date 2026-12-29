# Manual do usuário — Linux Clean Space 1.5.0

Este manual descreve a interface e as operações do **Linux Clean Space**. A interface detecta automaticamente o idioma do sistema na primeira abertura e suporta **Português**, **English** e **Español** (com troca instantânea em **Configurações**).

## Novidades desde a 1.0.0 (resumo até a v1.5.0)

Além das telas básicas detalhadas abaixo, o aplicativo passou a contar com:

- **Limpeza rápida do PC na Visão geral** (com tooltip `?`) e explorador **Pastas da Home** (incluindo pastas ocultas como `.minecraft`, `.gemini`, `Jogos`, com opção de fixar).
- **Aba dedicada `Histórico`** na barra lateral com gráfico de barras, filtro por texto, *Exportar auditoria (.md)* e **Desfazer lote**.
- **Dependências de jogos** (Proton-GE, runners de Steam/Bottles/Heroic/Lutris e prefixos `compatdata` órfãos) + seleção múltipla em lote em *Aplicativos instalados*.
- **Verificação profunda ao vivo** com maiores pastas em tempo real, resultado parcial ao cancelar, `Nova verificação` em destaque e `Apagar cache`.
- **Celular (Android via ADB, sem root)** em *Dispositivos › Celular* (USB ou Wi-Fi com mDNS e pareamento).
- **Configurações em 5 abas** (*Geral*, *Proteções*, *Dependências* com Órbita 3D interativa, *Limpeza e dados* separando caches do PC e do aplicativo, e *Sobre*), tema Claro/Escuro/Sistema e atualização integrada com **SHA-256**.

## Antes de começar

O aplicativo precisa de:

- Python 3.10+ e PyWebView 5.0+;
- PyGObject, GTK 3 e WebKitGTK 4.1;
- opcionalmente `pacman`/`paccache`, `flatpak`, `smartmontools`, `btrfs-progs`, `snapper`, `polkit`, `xdg-utils`, `adb` (para a seção *Celular*) e `libayatana-appindicator` (para a bandeja em segundo plano).

Consulte o guia da sua distribuição em [docs/installation](../installation/).

Ao abrir pela primeira vez, o Linux Clean Space cria a pasta de dados:

```text
~/.local/share/linux-clean-space
```

Ela guarda configurações, históricos e resultados de verificação. A pasta tem permissão `0700` (somente o seu usuário).

## Visão geral

A tela inicial mostra:

- os discos detectados e o espaço usado/livre de cada um;
- uma barra dividida por tipo: aplicativos e sistema, Flatpak, temporários e cache, pastas pessoais e outros;
- uma recomendação de limpeza segura, com o total recuperável;
- o resumo da lixeira;
- o histórico de limpezas da sessão atual.

O histórico de limpezas é zerado quando o computador é reiniciado. Isso é intencional: ele serve para acompanhar a sessão atual, não para manter um registro permanente.

Clique em um disco no topo para trocar a visão. O botão **“Liberar espaço agora”** abre a lista de categorias de limpeza.

## Limpeza segura

### Categorias

As categorias aparecem em três grupos:

1. **Seguro de limpar** — arquivos que o sistema ou os aplicativos recriam:
   - cache de aplicativos (`~/.cache`, exceto miniaturas);
   - miniaturas;
   - seus arquivos em `/tmp` com mais de 3 dias;
   - cache do npm;
   - shader cache da Steam;
   - cache de shaders da NVIDIA;
   - caches de Cargo, Gradle e Go, quando existem;
   - cache de aplicativos Flatpak;
   - coredumps;
   - cache de pacotes do pacman (mantém as duas versões mais recentes de cada pacote);
   - logs do `journald` acima de 200 MB.

2. **Confira antes** — itens que podem afetar algo que você usa:
   - pacotes órfãos (dependências que nenhum pacote instalado pede mais);
   - runtimes Flatpak sem uso.

3. **Só manual** — suas pastas pessoais (Documentos, Downloads, Imagens etc.). O aplicativo mostra o tamanho, mas não as limpa. Você decide o que remover no gerenciador de arquivos.

### Prévia e confirmação

Clique em **“Limpar agora”** para abrir a confirmação. A janela mostra:

- o espaço estimado por categoria;
- os arquivos incluídos, quando disponível;
- um aviso sobre o que será removido;
- a indicação de quais categorias pedem senha administrativa.

Nada é removido antes de você clicar em **“Limpar selecionados”**. Para cancelar, use **“Cancelar”**.

Categorias que pedem senha usam `pkexec` e a janela de autorização do sistema. A senha não passa pelo aplicativo.

### Modo simulação

Execute com `--dry-run` para simular toda a limpeza sem apagar nada:

```bash
linux-clean-space --dry-run
```

No modo simulação, a interface mostra **“modo simulação”** e as operações de limpeza apenas calculam o espaço que seria liberado. Use esse modo para conhecer o aplicativo ou testar em uma máquina nova.

### O que nunca é limpo automaticamente

- documentos, fotos, vídeos, downloads e configurações pessoais;
- arquivos em `/usr`, `/etc`, `/var`, `/boot` e outras áreas do sistema;
- chaves em `~/.ssh` e `~/.gnupg`;
- arquivos de outros usuários;
- arquivos dentro da lixeira (a não ser que você use **Esvaziar lixeira**).

## Aplicativos instalados

A aba **“Aplicativos instalados”** lista:

- pacotes do pacman;
- aplicativos Flatpak;
- nome, versão, tamanho e último uso estimado;
- filtros por nome e por “não usados recentemente”.

O último uso é uma **estimativa** baseada em dados disponíveis no sistema (como data de acesso, histórico do terminal e arquivos na pasta pessoal). Aplicativos em segundo plano podem parecer ativos mesmo sem uso interativo.

### Desinstalar

1. Clique no aplicativo.
2. Confira a prévia de dependências e o espaço que será liberado.
3. Confirme na janela seguinte.

Pacotes essenciais são bloqueados: kernel, `systemd`, `pacman`, drivers NVIDIA, Plasma, GRUB, bibliotecas básicas e outros componentes críticos. Se a remoção levar um pacote protegido como dependência, a operação é recusada.

No modo simulação, a desinstalação não executa `pacman` nem `flatpak`; apenas simula.

## Verificação profunda

A verificação analisa um local e monta um retrato do armazenamento. Ela **não apaga nada**.

### Escopos

- **Minha pasta pessoal** — seu `$HOME`;
- **Sistema (/)** — o disco raiz;
- outros discos montados.

A primeira verificação de um local é mais lenta porque ainda não há estimativa. Nas próximas, o aplicativo usa o histórico para calcular o tempo restante.

### Opções

- **Procurar também arquivos duplicados** — compara o conteúdo dos arquivos. É mais demorado, mas encontra cópias reais (não apenas nomes iguais).
- **Cancelar** — interrompe a verificação com segurança.

### Resultado

O resultado é dividido em cartões:

- **Lixo provável** — downloads incompletos, temporários esquecidos, coredumps, atalhos quebrados, pastas vazias antigas, `node_modules` de projetos parados e dados de apps Flatpak desinstalados;
- **Duplicados** — grupos de arquivos idênticos, com o espaço que pode ser recuperado;
- **Antigos e grandes** — arquivos grandes parados há mais de seis meses;
- **Arquivos grandes** — os maiores arquivos do local;
- **Pastas** — maiores pastas, com navegação por tamanho;
- **Uso por tipo** — vídeos, imagens, documentos, arquivos compactados, áudio e outros.

### Ações sobre arquivos

Ao selecionar um item, você pode:

- **Abrir pasta** — abre o gerenciador de arquivos no local;
- **Mover para a lixeira** — envia o item para a lixeira do sistema, com confirmação.

O aplicativo não apaga arquivos do resultado diretamente. Itens do sistema, de outros usuários ou em pastas sensíveis são recusados. A lixeira permite restaurar o item depois.

## Lixeira

A aba **“Lixeira”** mostra os itens da lixeira do sistema e, quando montadas, as lixeiras de outros discos.

- **Restaurar** — devolve o arquivo ao caminho original;
- **Esvaziar lixeira** — remove os itens definitivamente, com confirmação.

Esvaziar a lixeira é **definitivo**: não há como desfazer. O modo simulação não apaga nem esvazia.

## Integridade do disco

Esta área reúne diagnóstico e testes. A maior parte das operações é **somente leitura**.

### SMART

O aplicativo lê o autodiagnóstico SMART via `smartctl` e mostra:

- aprovado/reprovado;
- temperatura;
- tempo ligado e ciclos;
- setores realocados, pendentes e sem conserto;
- erros de mídia e de cabo;
- vida útil restante estimada em SSDs.

Os dados variam conforme o disco e a controladora. Alguns dispositivos não expõem todos os atributos.

### Teste de leitura

- **Verificação básica** — lê uma amostra de cada região do disco;
- **Verificação profunda** — lê uma faixa maior de cada região.

O teste é somente leitura: o disco é aberto com `O_RDONLY`. Ele pode demorar e deixar o sistema mais lento enquanto roda. É possível cancelar.

### Autotestes SMART

Você pode iniciar os autotestes curto e longo do próprio disco, quando suportados, e consultar o log. O resultado depende do firmware e do modelo.

### Isolamento de blocos defeituosos

Esta é uma operação **avançada e destrutiva**. Ela procura setores defeituosos e **formata uma partição**, apagando os dados dela. Use somente:

- em um disco que você pretende descartar ou reinstalar;
- com backup completo e verificado;
- sabendo exatamente qual partição foi selecionada.

O aplicativo mostra avisos e pede autorização administrativa. Se tiver dúvida, não use esta função.

## Snapshots do Btrfs

Quando o sistema usa Btrfs com Snapper, o aplicativo pode:

- contar os snapshots existentes;
- mostrar as datas mais antiga e mais recente;
- abrir o Btrfs Assistant ou o Snapper GUI, se estiverem instalados.

O Linux Clean Space **não cria, apaga nem restaura snapshots** por conta própria. Use a ferramenta apropriada para isso.

## Configurações

- **Considerar aplicativo sem uso após** — 30, 60, 90, 180 ou 365 dias. Afeta o filtro “Não usados recentemente”.
- **Abrir pasta** — abre `~/.local/share/linux-clean-space`.
- **Salvar configurações** — grava a preferência.
- **Desinstalar Linux Clean Space** — remove o atalho e a cópia criada por `--instalar`, além dos dados do aplicativo. Não remove documentos pessoais. Em uma instalação feita pelo `.deb` ou pelo pacote Arch, use o gerenciador de pacotes para remover o programa do sistema.

## Linha de comando

```text
linux-clean-space [opções]

--no-browser       não abre a janela; imprime o endereço local
--dry-run          simula limpezas, sem apagar
--keep-alive       não encerra ao fechar a janela
--instalar         cria atalho no menu do usuário
--desinstalar      remove o atalho e a cópia instalada
--port N           usa uma porta específica (0 = automática)
--versao           mostra a versão e sai
```

Exemplos:

```bash
linux-clean-space --versao
linux-clean-space --dry-run
linux-clean-space --no-browser
```

Para diagnóstico, `--no-browser` imprime uma URL local com token. A interface exige esse token; não compartilhe a URL enquanto o aplicativo estiver aberto.

## Dados e privacidade

- A interface HTTP escuta somente em `127.0.0.1`.
- Cada execução gera um token aleatório.
- Requisições com `Host` ou `Origin` inválidos são recusadas.
- Não há telemetria, login ou envio de dados para a internet.
- Configurações e históricos ficam em `~/.local/share/linux-clean-space`.
- A instalação opcional com `--instalar` grava o launcher em `~/.local/bin/linux-clean-space` e o atalho em `~/.local/share/applications/linux-clean-space.desktop`.

## Perguntas frequentes

**O Linux Clean Space apaga meus documentos?**
Não automaticamente. A limpeza atua em caches e temporários. A verificação profunda só move um arquivo para a lixeira depois que você seleciona e confirma.

**Preciso de root?**
Para ver o uso do disco e limpar seus próprios caches, não. Categorias do sistema (pacman, journal, coredumps) pedem autorização via `pkexec`.

**Por que o histórico de limpezas zerou?**
O histórico é mantido apenas durante a sessão atual e é limpo ao reiniciar o computador.

**Por que um aplicativo não pode ser desinstalado?**
Ele pode ser essencial para o sistema ou fazer parte das dependências de um pacote protegido.

**O teste de disco apaga dados?**
A verificação básica e a profunda são somente leitura. O isolamento de blocos defeituosos formata a partição e apaga dados.

**O AppImage funciona em qualquer distribuição?**
Ele precisa de Python 3, PyGObject, GTK 3 e WebKitGTK 4.1. Sem essas bibliotecas nativas, não abre. Veja o guia do AppImage.

**Onde reporto um problema?**
Abra uma issue em <https://github.com/mateusgg14/linux-clean-space/issues> com a versão, a distribuição, o ambiente gráfico e a mensagem de erro.
