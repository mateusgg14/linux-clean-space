# 🐧 Instalação no Arch Linux

O Linux Clean Space foi otimizado para o Arch Linux, integrando-se perfeitamente ao `pacman`.

## 📋 Pré-requisitos

Certifique-se de ter as seguintes dependências instaladas:
```bash
sudo pacman -S python python-pywebview webkit2gtk
```

## 🚀 Instalação via Código Fonte

1. **Clone o repositório:**
   ```bash
   git clone https://github.com/seu-usuario/linux-clean-space.git
   cd linux-clean-space
   ```

2. **Instale as dependências:**
   ```bash
   pip install -r src/requirements.txt
   ```

3. **Execute o aplicativo:**
   ```bash
   python src/main.py
   ```

4. **Instalação no Sistema (Atalho no Menu):**
   Para criar o ícone no seu menu de aplicativos, execute:
   ```bash
   python src/main.py --instalar
   ```

## 🗑️ Desinstalação

Para remover o atalho e a cópia instalada:
```bash
python src/main.py --desinstalar
```
