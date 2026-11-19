# 📦 Instalação no Debian / Ubuntu

Instruções para instalar o Linux Clean Space em distribuições baseadas em Debian.

## 📋 Pré-requisitos

Instale as dependências necessárias via terminal:
```bash
sudo apt update
sudo apt install python3 python3-pip python3-gi gir1.2-gtk-3.0 libwebkit2gtk-4.0-37
```

## 🚀 Instalação via Código Fonte

1. **Clone o repositório:**
   ```bash
   git clone https://github.com/seu-usuario/linux-clean-space.git
   cd linux-clean-space
   ```

2. **Instale as dependências do Python:**
   ```bash
   pip3 install -r src/requirements.txt
   ```

3. **Execute o aplicativo:**
   ```bash
   python3 src/main.py
   ```

4. **Instalação no Sistema (Atalho no Menu):**
   ```bash
   python3 src/main.py --instalar
   ```

## 🗑️ Desinstalação

```bash
python3 src/main.py --desinstalar
```
