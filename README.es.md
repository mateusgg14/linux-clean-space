<p align="center">
  <img src="assets/icons/linux-clean-space-128.png" width="96" height="96" alt="Icono de Linux Clean Space">
</p>

<h1 align="center">Linux Clean Space</h1>

<p align="center">
  <strong>Gestor de almacenamiento y limpieza segura para Linux.</strong><br>
  Mira qué ocupa espacio, limpia solo archivos recreables y cuida la salud de tu disco.
</p>

<p align="center">
  <a href="https://github.com/mateusgg14/linux-clean-space/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/mateusgg14/linux-clean-space/actions/workflows/ci.yml/badge.svg"></a>
  <a href="https://github.com/mateusgg14/linux-clean-space/releases"><img alt="Release" src="https://img.shields.io/github/v/release/mateusgg14/linux-clean-space?label=release&color=blue"></a>
  <a href="LICENSE"><img alt="Licencia" src="https://img.shields.io/badge/licencia-MIT-green.svg"></a>
  <img alt="Plataforma" src="https://img.shields.io/badge/plataforma-Linux-orange.svg">
  <img alt="Hecho con IA" src="https://img.shields.io/badge/hecho%20con-IA-purple.svg">
</p>

<p align="center">🤖 <strong>Hecho con IA</strong> — desarrollado con ayuda de inteligencia artificial, con la dirección, las elecciones y las pruebas de Mateus Bastos Santos y Rian Santos Terra Carlete.</p>

<p align="center"><a href="README.md">🇧🇷 Português</a> &nbsp;|&nbsp; <a href="README.en.md">🇺🇸 English</a> &nbsp;|&nbsp; 🇪🇸 <strong>Español</strong></p>

<p align="center">
  <a href="#funciones">Funciones</a> ·
  <a href="#seguridad-por-defecto">Seguridad</a> ·
  <a href="#instalación">Instalación</a> ·
  <a href="#uso-rápido">Uso rápido</a> ·
  <a href="#compatibilidad-y-validación-de-esta-versión">Compatibilidad</a> ·
  <a href="SECURITY.md">Política de seguridad</a>
</p>

![Vista general de Linux Clean Space](assets/screenshots/es/home.png)

## Qué es

> **Aviso de compatibilidad:** todas las versiones publicadas hasta ahora (`1.3.0`, `1.4.0`, `1.4.1`, `1.4.2`, `1.5.0`, `1.6.0` y `1.6.1`) han sido **probadas únicamente en CachyOS (Arch Linux)**. El soporte y los paquetes para **Debian, Ubuntu, Fedora** y otras distribuciones aún **no se han probado en equipos reales** y están previstos para validación en próximas actualizaciones.

**Linux Clean Space** reúne, en una ventana nativa, las herramientas que necesitas para entender y cuidar el almacenamiento de tu computadora:

- cuánto espacio ocupa cada disco, carpeta y aplicación;
- qué cachés y archivos temporales se pueden eliminar con seguridad;
- qué archivos son grandes, antiguos o duplicados;
- cómo está la salud del HDD/SSD y qué guarda todavía la papelera.

La interfaz es local y se ejecuta dentro de una ventana PyWebView/WebKitGTK. Ningún dato personal ni telemetría se envía a internet — las únicas conexiones externas son consultas puntuales a la API oficial de GitHub al comprobar/descargar actualizaciones o componentes opcionales (siempre verificados con SHA-256) y la búsqueda opcional de portadas de juegos en Steam/Itch.io solo cuando no existe portada local en las cachés de Steam/Heroic (limpiable en *Configuración › Limpieza y datos*). Ningún documento personal se borra automáticamente.

## Funciones

### Vista general del almacenamiento
Uso por disco, división por tipo (aplicaciones, Flatpak, temporales, carpetas personales), espacio libre y recomendaciones de limpieza segura.

### Limpieza segura
Categorías separadas por riesgo, con vista previa de los archivos y confirmación antes de eliminar:

- caché de aplicaciones (con protección automática de perfiles/inicios de sesión), miniaturas y archivos temporales antiguos;
- cachés de npm, Steam (incluso en discos secundarios), NVIDIA, Cargo, Gradle, Go y Bun;
- descargas incompletas detenidas hace más de 24h (movidas a la Papelera);
- versiones antiguas de paquetes de pacman (se conservan las dos más recientes);
- registros de `journald` por encima de 200 MB, coredumps y runtimes Flatpak sin uso;
- caché de aplicaciones Flatpak (los datos dejados por apps Flatpak desinstaladas aparecen en la verificación profunda);
- categorías adicionales en *Revisar antes*: paquetes huérfanos, kernels antiguos (conservando el actual y uno de respaldo), instantáneas antiguas de Snapper e imágenes sin uso de Docker/Podman (los volúmenes nunca se tocan).

Las categorías que exigen revisión (como los paquetes huérfanos) aparecen separadas y nunca se seleccionan solas. El modo `--dry-run` simula toda la limpieza sin borrar nada.

![Confirmación de limpieza](assets/screenshots/es/cleanup.png)

### Aplicaciones instaladas
Lista paquetes de pacman, aplicaciones Flatpak, aplicaciones instaladas manualmente, una pestaña dedicada de **Juegos** (juegos instalados de Steam — tanto **Steam Nativo** como **Steam Proton** — con portada, tamaño real incluyendo prefijo y shaders, protección y eliminación segura a la Papelera) y una pestaña de **Dependencias de juegos** (Proton-GE y runners de Steam, Bottles, Heroic y Lutris, además de prefijos Steam `compatdata` con nombre real, portada y estado) con nombre, versión, tamaño, origen y último uso estimado. Admite selección múltiple por lote, muestra las dependencias que se eliminarán, permite optar (desmarcado por defecto) por mover datos/runners a la Papelera y bloquea paquetes esenciales del sistema (kernel, systemd, controladores, entorno gráfico, etc.).

### Verificación profunda
Analiza la carpeta personal o un disco entero en busca de:

- archivos grandes y archivos antiguos;
- duplicados por contenido;
- uso por tipo de archivo y por carpeta;
- basura probable (descargas incompletas, temporales olvidados, datos de apps Flatpak ya eliminadas).

El resultado es solo de lectura. Durante el análisis, muestra las **carpetas más grandes en tiempo real** con barras proporcionales, contadores en vivo y guarda un **resultado parcial al cancelar**. La pantalla de resultados destaca **`Nuevo análisis`** e incluye un botón **`Borrar caché`**. Cuando eliges un elemento, la app puede moverlo a la papelera o abrir su carpeta, siempre con confirmación.

![Resultado de la verificación profunda](assets/screenshots/es/scan.png)

### Papelera e integridad del disco
Lista, restaura y vacía la papelera del sistema y la de otros discos montados. El área de integridad lee el SMART, hace una prueba de lectura de superficie y permite iniciar autocomprobaciones del disco. El aislamiento de bloques defectuosos es una operación avanzada y destructiva, con avisos explícitos.

### Configuración y datos locales
Encabezado compacto con logo de la distro y píldoras clicables de estado (`Sistema OK`, `Aplicación OK`, `Discos OK`, `Actualizado`), selector de **Idioma** (con detección automática del idioma del sistema al abrir por primera vez) y **Tema** (*Oscuro*, *Claro* o *Sistema*), además de **5 pestañas equilibradas**: *General* (segundo plano, días sin uso y datos), *Protecciones* (elementos protegidos, paquetes y carpetas ignoradas), *Dependencias*, *Limpieza y datos* (separando *Limpieza rápida del PC*, *Datos y cachés de la aplicación* y *Desinstalar*) y *Acerca de*.

![Configuración](assets/screenshots/es/settings.png)

### Dejar todo funcionando (Órbita 3D)
En **Configuración › Dependencias**, una órbita 3D interactiva muestra de un vistazo el estado de los 11 componentes esenciales y opcionales del sistema (auxiliar privilegiado, Polkit, SMART, UDisks2, `lsblk`, `journald`, ADB, Flatpak, `paccache`, Btrfs y `e2fsprogs`). Pasa el ratón para pausar, toca cualquier esfera para ver el detalle e instala lo que falte directamente desde la release oficial con verificación **SHA-256**.

![Dejar todo funcionando en Órbita 3D](assets/screenshots/es/orbit.png)

### Interfaz y experiencia

- **Tema Claro, Oscuro y Sistema** en toda la interfaz, con búsqueda global rápida compacta (`Buscar Ctrl+K`), barra lateral plegable (`Ctrl+B`) con logo de Tux, divisores entre grupos e icono propio para *Análisis profundo*, además de animaciones suaves que respetan la preferencia de movimiento reducido del sistema.
- **Configuración rediseñada:** encabezado compacto con detección mejorada del logo de la distro y píldoras clicables de estado (`Sistema OK`, `Aplicación OK`, `Discos OK`, `Actualizado`), **5 pestañas equilibradas** (*General*, *Protecciones*, *Dependencias*, *Limpieza y datos*, *Acerca de*) y órbita 3D interactiva para verificar e instalar componentes opcionales del sistema.
- **Pestaña dedicada `Historial`:** promovida a la barra lateral con contador de limpiezas, gráfico de barras, filtro por texto, *Exportar auditoría (.md)*, *Limpiar historial* y *Deshacer lote*.
- **Limpieza rápida, `Proyectos` y `Carpetas de Home` en Resumen:** franja directa **Limpieza rápida del PC** con tooltip `?`, explorador **Carpetas de Home** (incluyendo ocultas como `.minecraft`, `.gemini`, `Juegos`), gestor **Proyectos (Antigravity y Dev)** con alertas de Git y limpieza de build (`node_modules`, `target/`, `.venv`, `build/`, `dist/`), nueva categoría **Cachés de herramientas de IA** y carpetas personales separadas de las cachés limpiables en Mosaico.
- **Motor auxiliar en Rust (`lcs-scan`):** binario ligero opcional (cero dependencias externas, incluido en el AppImage) que acelera en paralelo *Carpetas de Home*, *Proyectos*, el precálculo de *Resumen* y el hash SHA-256 de duplicados — con respaldo automático en Python.
- **Aplicaciones instaladas renovadas:** pantalla única limpia, casillas más grandes (`28px`), animación de selección hacia la píldora inferior y detalles en acordeón (de uno en uno).
- **Idiomas:** portugués, inglés y español — detecta automáticamente el idioma del sistema al abrir por primera vez (`LC_ALL`/`LANG`) y puede cambiarse al instante en Configuración.
- **Selector de discos** en tarjetas (SSD/HDD/NVMe, modelo, espacio libre y total), unidades binarias estandarizadas (`KiB/MiB/GiB/TiB`) con capacidad nominal entre paréntesis y leyenda interactiva en el gráfico de disco.
- **Limpieza visible sin desplazarse:** acción principal arriba del pliegue, división en **Archivos pesados** (`≥ 100 MiB`) y **Archivos más ligeros** (`< 100 MiB`), selector **Mosaico / Lista** y aviso permanente cuando el modo simulación (`--dry-run`) está activo.
- **Papelera más segura:** nada premarcado al abrir, búsqueda/ordenación y separación clara entre **Restaurar seleccionados**, **Vaciar seleccionados** y **Vaciar todo**. Las categorías de usuario van a la papelera; las de sistema se borran definitivamente y están etiquetadas como tal.
- **Integridad del disco en vivo:** lectura SMART sin privilegios elevados mediante **UDisks2** (SATA y NVMe) con respaldo **sysfs/hwmon**, indicadores visuales graduados (temperatura, tiempo encendido, vida útil NVMe), cuadrícula cuadrada en la Prueba de superficie, resultados guardados por disco con botón **Borrar caché** y tiempo de uso en días, meses y años.
- **Teléfono Android vía ADB (sin root):** sección **Dispositivos › Teléfono** con conexión USB o Wi-Fi (descubrimiento mDNS, emparejamiento inicial, formateo inteligente de IP sin puntos como `19216815038421` o `50:38421` y guía *¿Cómo conectar?*), gráfico circular multicolor, barras de almacenamiento/batería, actualización automática al desbloquear y 4 pestañas (*Resumen*, *Aplicaciones* Usuario/Sistema, *Análisis profundo* con duplicados y *Papelera del teléfono* con `.nomedia` y vaciado rápido por lote).
- **Aplicaciones instaladas manualmente:** detección de apps en `~/.local/share/applications`, etiquetas de origen, botón **Abrir** y eliminación segura a la Papelera con vista previa.
- **Segundo plano y actualizaciones:** opción **Mantener activo en segundo plano** en la bandeja del sistema (`AyatanaAppIndicator3`), botón `GitHub ↗` y comprobación automática cada 30 minutos de nuevas versiones del repositorio.
- **Desinstalación con vista previa:** antes de eliminar una app, muestra qué dependencias exclusivas salen con ella, cuáles se quedan y permite optar (desmarcado por defecto) por mover también los datos, cachés y runners de la app a la Papelera.
- **Dependencias de juegos (Proton-GE, Wine, Vulkan, lib32):** pestaña dedicada en *Aplicaciones instaladas* con selección múltiple por lote, botón **Seleccionar sin uso**, detección de **prefijos Steam `compatdata` huérfanos** y detección automática de Proton-GE y runners opcionales (Steam, Bottles, Heroic, Lutris) con origen, uso real por launcher, versiones antiguas/duplicadas y descargas incompletas.
- **Descargas incompletas y Elementos protegidos:** categoría en Vista general para descargas detenidas por más de 24h (movidas a la Papelera) y modal **Protegidos** en Vista general y Configuración para gestionar protecciones en un clic.
- **Búsqueda y filtros avanzados** en la lista unificada de aplicaciones (incluidos tokens como `tamanho:>100mb` y `estado:orfao`) con filtros recogidos detrás del botón **Filtros**.

## Seguridad por defecto

- **Nada personal se borra automáticamente.** Las cachés y los temporales son recreables; los documentos, las fotos, la configuración y los archivos del sistema quedan fuera de la limpieza.
- **Confirmación e informe previo.** Cada limpieza muestra la lista, el destino (*Papelera* o *Definitivo*), el espacio estimado y permite exportar un informe `.md` antes de actuar.
- **Papelera restaurable (PC y teléfono).** Los archivos del usuario van a la papelera (con deshacer por lote en el historial y `.nomedia` en la papelera del teléfono) y se restauran en un clic.
- **Modo simulación al mismo nivel que limpiar.** El botón **Simular** aparece junto a **Limpiar ahora** (y en la confirmación), y abrir con `--dry-run` muestra un aviso amarillo permanente en todas las pantallas sin borrar nada.
- **Categorías de riesgo separadas y paquetes esenciales protegidos.** Los paquetes huérfanos y runtimes sin uso exigen revisión; kernel, systemd, pacman, controladores NVIDIA, Plasma y GRUB están bloqueados.
- **Auditoría local y actualizaciones verificadas.** Registro local consultable/exportable y verificación **SHA-256** antes de aplicar actualizaciones del AppImage.
- **Probado automáticamente.** **293 pruebas automatizadas** (`unittest`) cubren rutas de borrado, detector de perfiles, papelera, deshacer por lote, `--dry-run`, bloqueos de seguridad, motor Rust (`lcs-scan`), proyectos, cachés de la app, carpetas de Home, API HTTP, idioma/traducciones y navegación de la interfaz — siempre en un `HOME` aislado.
- **Local y sin telemetría.** Servidor HTTP solo en `127.0.0.1` con token por sesión, validación de `Host`/`Origin` y permisos privados (`0700`/`0600`). Las únicas peticiones externas son consultas oficiales a GitHub para buscar actualizaciones o descargar componentes solicitados por el usuario (sin rastreo).

![Modo simulación (--dry-run) en Linux Clean Space](assets/screenshots/es/dry-run.png)

## Instalación

Elige el formato adecuado para tu distribución. Los archivos siguientes son los nombres exactos publicados en la versión `v1.6.1`.

| Sistema | Archivo | Guía |
|---|---|---|
| Arch Linux / CachyOS | `PKGBUILD` | [Arch Linux](docs/installation/arch.md) |
| Ubuntu 24.04+ / Debian 13+ | `linux-clean-space_1.6.1_all.deb` | [Debian y Ubuntu](docs/installation/debian_ubuntu.md) |
| Cualquier Linux con GTK 3 + WebKitGTK 4.1 | `Linux-Clean-Space-1.6.1-x86_64.AppImage` | [AppImage](docs/installation/appimage.md) |
| Fedora | AppImage o código fuente (experimental) | [Fedora](docs/installation/fedora.md) |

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

El paquete usa `python3-webview` de la distribución (Ubuntu 24.04 y Debian 13 ya lo incluyen). Si el repositorio `universe` está desactivado en Ubuntu, actívalo antes con `sudo add-apt-repository universe`.

### AppImage

```bash
chmod +x Linux-Clean-Space-1.6.1-x86_64.AppImage
./Linux-Clean-Space-1.6.1-x86_64.AppImage
```

El AppImage incluye el código de la aplicación y pywebview, pero usa el Python, PyGObject, GTK 3 y WebKitGTK 4.1 del sistema. Consulta los paquetes necesarios en la [guía del AppImage](docs/installation/appimage.md).

### Desde el código fuente

```bash
git clone https://github.com/mateusgg14/linux-clean-space.git
cd linux-clean-space
python3 src/main.py
```

Dependencias por distribución:

```bash
# Arch / CachyOS
sudo pacman -S --needed python python-pywebview python-gobject gtk3 webkit2gtk-4.1

# Ubuntu / Debian
sudo apt install python3 python3-webview python3-gi python3-gi-cairo \
  gir1.2-gtk-3.0 gir1.2-webkit2-4.1

# Fedora (pywebview no está en los repositorios oficiales; consulta la guía)
sudo dnf install python3 python3-gobject gtk3 webkit2gtk4.1
```

Para crear un acceso directo en el menú de aplicaciones de tu usuario:

```bash
python3 src/main.py --instalar
```

Para eliminarlo después:

```bash
python3 src/main.py --desinstalar
```

## Uso rápido

1. Abre la aplicación desde el menú o con el comando `linux-clean-space`.
2. En **Resumen**, revisa el espacio usado y haz clic en **Marcar lo seguro**.
3. Revisa las categorías (usa **Ver dentro ›** o **Simular** para probar antes) y haz clic en **Limpiar ahora**.
4. Usa **Análisis profundo** para encontrar archivos grandes, antiguos, duplicados o posible basura.
5. Usa **Papelera** para restaurar o vaciar elementos (o **Deshacer lote** en el Historial).
6. Usa **Salud del disco** para consultar el SMART en vivo y probar la superficie del disco.
7. Usa **Teléfono (Android)** para analizar y limpiar un móvil por ADB (USB o Wi-Fi) y **Configuración › Dependencias** para revisar los componentes del sistema.

El manual completo está en [docs/usage/manual.md](docs/usage/manual.md).

## Requisitos

- Linux (el código es Python puro; los paquetes de esta versión se generaron para `x86_64`).
- Python 3.10 o más reciente.
- PyWebView 5.0 o más reciente.
- PyGObject, GTK 3 y WebKitGTK 4.1.
- Opcionales: `pacman`/`paccache`, `flatpak`, `smartmontools`, `btrfs-progs`, `snapper`, `polkit`, `xdg-utils`, `adb` (`android-tools`, para la sección Teléfono) y `libayatana-appindicator` (para el icono en la bandeja en segundo plano).

## Compatibilidad y validación de esta versión

| Entorno | Estado |
|---|---|
| CachyOS (Arch), código fuente + ventana nativa | **Probado** (293 pruebas automatizadas) |
| AppImage (CachyOS / KDE Plasma / Wayland) | **Probado** (ventana nativa, icono Wayland, bandeja del sistema y SMART en vivo) |
| Paquete Arch (`1.6.1` y anteriores) | **Probado en CachyOS** (generado e instalado con `makepkg` / `pacman`) |
| Paquete `.deb` (Debian / Ubuntu) | Generado e inspeccionado en CI (Ubuntu 24.04); **no probado** en equipo real (previsto para próximas actualizaciones) |
| Ubuntu / Debian reales | **No probado** — validación prevista para próximas actualizaciones |
| Fedora | **Experimental / no probado** — previsto para próximas actualizaciones |

**Historial de pruebas por versión:** `1.3.0`, `1.4.0`, `1.4.1`, `1.4.2`, `1.5.0`, `1.6.0` y `1.6.1` se probaron únicamente en **CachyOS (Arch)**; Debian, Ubuntu y otras distros aún no se han probado en sistemas reales.

> **¿Lo probaste en Ubuntu, Debian, Fedora u otra distro?** [Envía un informe de compatibilidad](https://github.com/mateusgg14/linux-clean-space/issues/new?template=distro_compatibility.md) para ayudar a validar el soporte.

Estas limitaciones se detallan en las guías de instalación y en el [informe de pruebas](docs/development/testing.md).

## Desarrollo y pruebas

```bash
python3 -m py_compile src/main.py src/armazenamento.py src/helper.py src/celular.py
python3 -m unittest discover -s tests -v
```

La suite cubre rutas de limpieza, bloqueos de seguridad, API HTTP, autenticación, configuración e instalación y desinstalación en un `HOME` temporal. Ninguna prueba usa los datos reales del usuario.

- [Arquitectura y seguridad](docs/development/architecture.md)
- [Pruebas y limitaciones](docs/development/testing.md)
- [Empaquetado](packaging/README.md)
- [Notas de la versión 1.6.1](docs/release-notes/v1.6.1.md)
- [Notas de la versión 1.6.0](docs/release-notes/v1.6.0.md)
- [Notas de la versión 1.5.0](docs/release-notes/v1.5.0.md)
- [Notas de la versión 1.4.2](docs/release-notes/v1.4.2.md)
- [Notas de la versión 1.4.1](docs/release-notes/v1.4.1.md)
- [Notas de la versión 1.4.0](docs/release-notes/v1.4.0.md)
- [Notas de la versión 1.3.0](docs/release-notes/v1.3.0.md)
- [Notas de la versión 1.2.0](docs/release-notes/v1.2.0.md)
- [Notas de la versión 1.1.0](docs/release-notes/v1.1.0.md)
- [Notas de la versión 1.0.0](docs/release-notes/v1.0.0.md)

## Estructura del repositorio

```text
src/                  Backend en Python y entrada PyWebView
assets/icons/         Icono y logotipo
assets/screenshots/   Capturas reales de la interfaz
docs/installation/    Guías por distribución
docs/usage/           Manual del usuario
docs/development/     Arquitectura y pruebas
docs/release-notes/   Notas de lanzamiento
packaging/            Arch, Debian, AppImage y metadatos comunes
tests/                Pruebas automatizadas
```

## Limitaciones conocidas

- Las funciones específicas de Arch (pacman, `paccache`, huérfanos) no están disponibles en otras distribuciones; la interfaz se adapta a lo que existe en el sistema.
- SMART depende del disco, de la controladora y de `smartmontools`; algunos dispositivos no exponen todos los atributos.
- El aislamiento de bloques defectuosos **formatea una partición** y debe usarse solo como último recurso, con copia de seguridad.
- El AppImage depende de las bibliotecas nativas del sistema y no funciona en entornos sin GTK 3/WebKitGTK 4.1.
- La actualización integrada en la app (con verificación SHA-256, renombrado del archivo y sincronización automática del acceso directo) funciona para el formato **AppImage**; en paquetes nativos (Arch/`.deb`), la app abre la página oficial de la release para actualizar con el gestor de paquetes.

## Contribución

Las contribuciones, los informes de errores y las sugerencias son bienvenidos. Lee [CONTRIBUTING.md](CONTRIBUTING.md) antes de abrir un pull request.

## Licencia

Distribuido bajo la licencia MIT. Consulta [LICENSE](LICENSE).

Avisos de dependencias de terceros: [packaging/THIRD_PARTY_NOTICES.md](packaging/THIRD_PARTY_NOTICES.md).

---

Desarrollado por **Mateus Bastos Santos** y **Rian Santos Terra Carlete**, con ayuda de inteligencia artificial en el desarrollo, la revisión de código, las pruebas y la documentación.
