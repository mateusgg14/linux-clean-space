# Third-party notices

Linux Clean Space itself is distributed under the MIT License (see `LICENSE`).

## Runtime dependencies

The application uses the Python standard library and, for the desktop window,
[pywebview](https://pywebview.flowrl.com/). PyWebView is distributed under the
BSD 3-Clause License and depends on:

- [bottle](https://bottlepy.org/) — MIT License
- [proxy_tools](https://pypi.org/project/proxy-tools/) — MIT License
- [typing_extensions](https://pypi.org/project/typing-extensions/) — Python
  Software Foundation License 2.0

On Linux, PyWebView uses the system GTK 3 / WebKitGTK 4.1 stack through
PyGObject. Those libraries are provided by the distribution and are not
redistributed by this project.

## Icons and artwork

The Linux Clean Space logo (penguin throwing paper into a trash bin) was created
for this project and is distributed under the same MIT License.

## Optional external commands

Linux Clean Space calls system tools that are not bundled with it, including
`pacman`, `paccache`, `flatpak`, `journalctl`, `smartctl`, `pkexec`, `snapper`
and `xdg-open`. Their licenses are the ones from the corresponding
distribution packages.
