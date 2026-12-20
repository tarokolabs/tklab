# 設定檔

[English](configuration.md) | 繁體中文

設定檔是 `$XDG_CONFIG_HOME/tklab/config.toml`（預設 `~/.config/tklab/config.toml`）。`tklab init` 會產生含註解的檔案。

## 設定

### `[pve]`

| 設定 | 預設 | 意義 |
|---|---|---|
| `url` | 必填 | 例如 `https://pve-node1:8006` |
| `token_id` | 必填 | 開班用的 token，`user@realm!tokenid` |
| `build_token_id` | `token_id` | `create template` 用的 token |
| `node` | 必填 | 新 VM 放哪個節點；`"auto"` 分散到線上的節點 |
| `nodes` | 全部線上節點 | `auto` 可以用哪幾台，例如 `["pve-node6", "pve-node7"]` |
| `pool` | 必填 | tklab 碰的每台 VM 都在這個 pool |
| `storage` | 必填 | 能放 images、snippets、import 的共用儲存 |
| `clone_storage` | 無 | 學員 VM 用的節點本機儲存，見[下面](#vm-磁碟放哪裡) |
| `clone_parallel` | `2` | 有 `clone_storage` 時，同時進行的 clone 加遷移台數 |
| `template` | 必填 | 範本的 VMID |
| `vmid_range` | 必填 | 學員 VM 的 VMID，`[3100, 3199]` |
| `bridge` | 必填 | VM 接的 bridge |
| `ca_file` | 系統的 CA | PVE 的 CA |

PVE 的 TLS 一律驗證。自簽 CA 用 `ca_file` 指定（PVE 上的 `/etc/pve/pve-root-ca.pem`）。

### `[guacamole]`

| 設定 | 預設 | 意義 |
|---|---|---|
| `url` | 必填 | 例如 `https://guac.example` |
| `username` | 必填 | 服務帳號 |

### `[vm]`

| 設定 | 預設 | 意義 |
|---|---|---|
| `cores` | `8` | CPU 核數 |
| `memory` | `24576` | MiB |
| `balloon` | `8192` | MiB |
| `disk` | `"60G"` | clone 後的磁碟大小 |

[班級檔](classes.zh-TW.md#班級檔)可以蓋過這些值。

### `[template]`

| 設定 | 預設 | 意義 |
|---|---|---|
| `image_url` | 必填 | Debian cloud image |
| `image_sha512` | 必填 | 它的 checksum |
| `tk8s_version` | `"main"` | 要裝的 tk8s tag 或 branch，v2026.10.7 以上 |
| `k8s` | 那個 tk8s 版本的預設 | 預拉哪個 Kubernetes 版本的 image |
| `snippets_dir` | 無 | 儲存的 `snippets/`，有掛在這台機器上時才填 |
| `disk` | `"12G"` | 範本自己的磁碟，保持小一點 |

## VM 磁碟放哪裡

**linked clone**，沒設 `clone_storage`：11 秒一台，但所有 I/O 都走共用儲存。

**full clone**，例如設 `clone_storage = "local-lvm"`：學員 VM clone 到目標節點的本機儲存，磁碟 I/O 不再經過 NAS，開班每台約 1 到 2 分鐘。`node = "auto"` 會挑該儲存剩餘空間最多的節點，剩不到 32 GiB 的跳過。互動式 `init` 看到節點有 lvmthin／zfs 儲存時會問這題。

範本磁碟本身只有 `template.disk` 大，clone 後才放大到 `vm.disk`，因為 full clone 與遷移搬的是整顆虛擬磁碟。

full clone 都在範本所在的節點上做，再遷移到目標節點，所以這一段另外限流。`clone_parallel` 是範本節點上同時進行的 clone 加遷移台數，跟 `--parallel` 分開：`--parallel 8` 也不會讓八台同時搬資料。

## secret

token 與密碼從環境變數或設定檔旁的 `secrets.env`（權限 0600，`init` 寫的）讀，環境變數優先。

| 變數 | secret |
|---|---|
| `TK_LAB_PVE_TOKEN` | 開班用的 PVE token |
| `TK_LAB_PVE_BUILD_TOKEN` | `create template` 用的 PVE token |
| `TK_LAB_GUAC_PASSWORD` | Guacamole 服務帳號的密碼 |
| `TK_LAB_GUAC_TOTP_SECRET` | 它的 TOTP secret，Guacamole 要求 TOTP 時才有 |
