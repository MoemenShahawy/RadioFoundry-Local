# RadioFoundry Local

<img src="packaging/foundry-1024.png" alt="RadioFoundry Local logo" width="112">

RadioFoundry Local is a desktop launcher for the Baofeng DM-32UV. It keeps a copy of the RadioFoundry flasher and your saved firmware builds on your computer, so you can install, back up, or restore the radio without an internet connection.

When you’re online, **Check GitHub** compares upstream `main` with the last build you prepared. The changelog shows DM-32UV changes and shared firmware code. You can read the commits and see which files changed before deciding whether to prepare a newer build. The app gets the compiled firmware from RadioFoundry’s build service and checks it against the manifest.

If the latest commit needs a flasher that RadioFoundry hasn’t deployed yet, **Prepare published build** saves the commit the flasher site is serving. You can check GitHub again to see when the newer build is ready.

## Getting started

1. Download a package from [Releases](https://github.com/MoemenShahawy/RadioFoundry-Local/releases/latest). On Windows, run the installer or extract the entire portable ZIP before opening the EXE. On Linux, choose the package format you normally use.
2. Open **RadioFoundry Local**. It uses an installed copy of Chrome, Edge, or Chromium in app mode. Connect the DM-32UV with its programming cable when the flasher asks for it.
3. Set your radio profile to **Standard RF** or **RF-B**. Choose RF-B for `DM32_NRFB_050_20260529`. Both profiles use the same `dm32` firmware. The radio detects its RF hardware when it starts, and the app tracks each profile’s flash history separately.
4. Use **Back up radio** to save program memory and calibration before the first install. If you already have a matching manufacturer file, **Use manufacturer firmware** can validate its voice codec and skip the program-memory read. You can still save calibration and data.

The included RadioFoundry firmware needs a codec source for DMR voice. For stock recovery on an RF-B radio, keep that radio’s own backup or the exact NRFB 050 manufacturer firmware. Older 046–049 stock images can leave its receiver inoperative. [DM-32UV hardware notes](https://github.com/RadioFoundry/RadioFoundry/blob/main/docs/spec/hardware-dm32.md#810-two-rf-sections)

## Install notes

- **Windows** has a setup EXE and a portable ZIP. The portable app stores its builds and preferences next to the EXE as long as `portable.flag` is there.
- **Linux** has `.deb`, `.rpm`, AppImage, and Flatpak packages. The Flatpak uses Freedesktop Platform 25.08 and host-launch permission so it can open your host browser. Your browser also needs permission to use the serial device.
- **macOS** has one DMG for Apple Silicon and Intel. Open it and drag RadioFoundry Local into Applications.
- **From source**, run `python3 launch.py` with Python 3.10 or newer. Windows users can also run `Start RadioFoundry Local.cmd`.

The **RadioFoundry** and **Vintage radio** themes are available in the top bar. **Practice mode** uses a simulated radio so you can explore the workflow without plugging one in.

This project reuses the flasher, firmware, and artwork from the [RadioFoundry project](https://github.com/RadioFoundry/RadioFoundry). The included upstream files carry their original notices. See [LICENSE](LICENSE) and [AUTHORS](AUTHORS).
