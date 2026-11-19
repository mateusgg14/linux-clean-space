# 📖 Manual do Usuário - Linux Clean Space

Bem-vindo ao **Linux Clean Space**. Este guia ajudará você a navegar pelas funcionalidades do aplicativo.

## 🏠 Visão Geral

O aplicativo é dividido em três áreas principais:

### 1. Dashboard de Armazenamento
Aqui você vê quanto espaço tem em cada disco. A barra de cores indica o que está ocupando mais espaço (Sistema, Usuário, Outros).

### 2. Centro de Limpeza
Esta é a área onde você recupera espaço. 
- **Categorias Seguras:** Itens que o sistema recria automaticamente (Caches, Temporários). Pode limpar sem medo.
- **Categorias de Atenção:** Itens como "Pacotes Órfãos". O app mostrará a lista para você conferir antes de apagar.
- **Botão Limpar:** Executa a remoção dos arquivos selecionados.

### 3. Gestão de Aplicativos
Uma lista de tudo o que está instalado no seu PC.
- Você pode ver o tamanho de cada app.
- **Desinstalação:** Clique no app para removê-lo. 
- ⚠️ **Proteção do Sistema:** Apps essenciais (Kernel, Drivers NVIDIA, Systemd) estão bloqueados para evitar que você quebre o sistema.

## 🛡️ Segurança e Privacidade

- **Não apagamos documentos:** O app nunca apaga suas fotos, vídeos ou documentos pessoais, a menos que você explicitamente use a função de "Arquivos Grandes" e decida apagá-los manualmente via gerenciador de arquivos.
- **Dados Locais:** Todas as suas configurações ficam guardadas em `~/.local/share/linux-clean-space`.
- **Privilégios:** Para limpar caches do sistema (como o `pacman`), o app solicitará sua senha via `pkexec` (janela padrão do Linux).

## ❓ Perguntas Frequentes (FAQ)

**O app é seguro?**
Sim. Ele utiliza comandos padrão do sistema (`pacman`, `flatpak`, `journalctl`) e possui travas de segurança para não apagar arquivos críticos.

**Por que alguns apps não podem ser desinstalados?**
Para garantir a estabilidade do seu Linux, pacotes base do sistema são protegidos.
