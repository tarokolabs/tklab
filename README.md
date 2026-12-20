# tklab

English | [繁體中文](README.zh-TW.md)

A tool for instructors. One command creates a VM with [tk8s](https://github.com/tarokolabs/tk8s) preinstalled for every student on Proxmox VE, and in Guacamole an account per student with two connections, SSH and browser. One command removes the whole class afterwards. The instructor's machine does not need tk8s.

## Requirements

- Proxmox VE 8 or newer
- Guacamole 1.5 or newer
- [uv](https://docs.astral.sh/uv/) on the instructor's machine

## Install

```bash
uv tool install git+https://github.com/tarokolabs/tklab
tklab init             # interactive: asks about PVE, storage, bridge and Guacamole, then sets everything up
tklab create template  # builds the template from a Debian cloud image, once
```

What these two do, and how to run them without prompts: [Prepare PVE and Guacamole](docs/setup.md).

## Run a class

```bash
tklab create class k8s-101 --students 20 --init-cluster default --expires 2026-10-20
tklab describe class k8s-101 --roster   # accounts, passwords and errors
tklab delete class k8s-101
```

If some students fail, remove the cause and run the same `create class` again: finished students are left alone and the others continue from where they stopped.

## Commands

```
tklab init [pve|guacamole] [--manual] [-f FILE] [--pve-url … --storage … --guacamole-url …]
tklab create template [--k8s 1.36.8] [--node NAME]
tklab create class <class> --students N [--init-cluster default|ha|FILE.yaml] [--expires 2026-10-20] [--node NAME|auto] [--cores N] [--memory MiB] [--parallel N]
tklab create class -f k8s-101.toml [--parallel N]
tklab get classes
tklab describe class <class> [--roster] [-o toml]
tklab delete class <class> [--yes]
tklab delete class --expired [--yes]
```

| Exit code | Meaning |
|---|---|
| 0 | success |
| 1 | a student failed, a delete left something behind, or PVE or Guacamole returned an error (one line, not a traceback) |
| 2 | wrong usage or configuration |

`TK_ASSUME_YES=1` is the same as `--yes`.

## Documentation

- [Run a class](docs/classes.md): class files, a cluster for every student, the roster, continuing after a failure.
- [Configuration](docs/configuration.md): every setting, where VM disks live, secrets.
- [Prepare PVE and Guacamole](docs/setup.md): `init`, the template, permissions.

## License

GPL-2.0-or-later.
