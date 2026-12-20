# tklab

[English](README.md) | 繁體中文

給講師用的工具：一道指令在 Proxmox VE 上為每位學員建一台預裝 [tk8s](https://github.com/tarokolabs/tk8s) 的 VM，並在 Guacamole 建好該學員的帳號與 SSH、瀏覽器兩條連線；課程結束一道指令整批清掉。講師機不需要裝 tk8s。

## 需求

- Proxmox VE 8 以上
- Guacamole 1.5 以上
- 講師機上有 [uv](https://docs.astral.sh/uv/)

## 安裝

```bash
uv tool install git+https://github.com/tarokolabs/tklab
tklab init             # 互動式：問 PVE、儲存、bridge、Guacamole，然後全部建好
tklab create template  # 從 Debian cloud image 做範本，做一次
```

這兩步做了什麼、怎麼不用互動執行，見[準備 PVE 與 Guacamole](docs/setup.zh-TW.md)。

## 開一班

```bash
tklab create class k8s-101 --students 20 --init-cluster default --expires 2026-10-20
tklab describe class k8s-101 --roster   # 帳號、密碼與失敗原因
tklab delete class k8s-101
```

有學員失敗時，把原因排除後再跑一次同一道 `create class`：已完成的學員不動，其他的從中斷處接下去。

## 指令

```
tklab init [pve|guacamole] [--manual] [-f FILE] [--pve-url … --storage … --guacamole-url …]
tklab create template [--k8s 1.36.8] [--node NAME]
tklab create class <班名> --students N [--init-cluster default|ha|FILE.yaml] [--expires 2026-10-20] [--node NAME|auto] [--cores N] [--memory MiB] [--parallel N]
tklab create class -f k8s-101.toml [--parallel N]
tklab get classes
tklab describe class <班名> [--roster] [-o toml]
tklab delete class <班名> [--yes]
tklab delete class --expired [--yes]
```

| 結束碼 | 意義 |
|---|---|
| 0 | 成功 |
| 1 | 有學員失敗、刪除有殘留，或 PVE／Guacamole 回錯（一行訊息，不是 traceback） |
| 2 | 用法或設定錯誤 |

`TK_ASSUME_YES=1` 等同 `--yes`。

## 文件

- [開班](docs/classes.zh-TW.md)：班級檔、每位學員一個叢集、名冊、失敗後續建。
- [設定檔](docs/configuration.zh-TW.md)：每個設定、VM 磁碟放哪裡、secret。
- [準備 PVE 與 Guacamole](docs/setup.zh-TW.md)：`init`、範本、權限。

## 授權

GPL-2.0-or-later。
