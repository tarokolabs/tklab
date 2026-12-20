# 準備 PVE 與 Guacamole

[English](setup.md) | 繁體中文

這件事做一次，分兩步：`tklab init`，然後 `tklab create template`。

## `tklab init`

依序做三件事，每一件都可以重跑，存在就補齊或略過：

1. **設定檔** `$XDG_CONFIG_HOME/tklab/config.toml`。給值方式見下面的[三種方式](#三種給值方式)。
2. **PVE**：建七個角色、使用者 `lab@pve`、pool、兩個 token、ACL，並把 PVE 的 CA 抓到 `pve-root-ca.pem` 給設定檔的 `ca_file`。需要管理員：互動式會隱藏輸入密碼，非互動式從 `TK_LAB_PVE_ADMIN_PASSWORD` 讀（帳號用 `--pve-admin`，預設 `root@pam`）。
3. **Guacamole**：建服務帳號 `tklab`、只給三個權限、有 TOTP 就幫它註冊。管理員密碼從隱藏輸入或 `TK_LAB_GUAC_ADMIN_PASSWORD` 讀（帳號 `--guacamole-admin`，預設 `guacadmin`）。

管理員密碼只在當下使用，不寫檔、不進 log。產生的 secret（兩個 PVE token、Guacamole 密碼與 TOTP secret）寫在 `$XDG_CONFIG_HOME/tklab/secrets.env`（權限 0600）；同名環境變數有設會優先。

`tklab init pve` 與 `tklab init guacamole` 只做一邊。範本重建後 PVE 會清掉 `/vms/3900` 的 ACL，跑一次 `init pve` 就補回。

### 三種給值方式

- **互動式**，什麼參數都不給。會先登入 PVE，只列出能放 images、snippets、import 的共用儲存，以及實際存在的 bridge 與節點讓你選。Debian 映像的 sha512 自動抓。
- **參數**：`--pve-url`、`--storage`、`--guacamole-url` 必填，其餘有預設。sha512 一樣自動抓。
- **`-f FILE`**，用預先寫好的檔案。原樣複製，所以檔案本身要填好 `template.image_sha512`。

### 不把管理員密碼交給 tklab

`--manual` 會印出等價的 `pveum` 腳本與 Guacamole 的設定清單，由你自己套用。

## `tklab create template`

`pve.node` 是 `auto` 時要加 `--node`。

1. 第一次跑只會把 cloud-init 的 snippet 寫到本機並印出 `scp` 指令。PVE 的 API 不收 snippets，得自己複製到儲存的 `snippets/` 一次。講師機如果掛了那個目錄，設 `template.snippets_dir` 就會直接寫進去。
2. 再跑一次。它會匯入映像，第一次開機時裝 tk8s、xrdp 與瀏覽器，以 `tkctl pull images` 把建叢集要的全部 image 拉進 tk8s 的共用 image store，以 `tkctl create cluster --phase nodes/cni-plugins` 裝 CNI plugins，然後關機轉成範本。約 15 分鐘，之後每台學員 VM 建叢集都不必再下載。

需要 tk8s v2026.10.7 以上。沒設 `template.k8s` 或 `--k8s` 就跟那個 tk8s 版本的預設 Kubernetes 走，跟學員 VM 裡 `tkctl create cluster` 挑的一樣；釘別的版本只對叢集也建那個版本的班有用。

**改了設定之後**，再跑一次 `create template`。snippet 寫死了 tk8s 版本與預拉版本，所以 tklab 會發現儲存上的 snippet 已經過期，重寫本機那份並再印一次 `scp` 指令（有 `snippets_dir` 就直接改寫）。

**失敗的時候**，VM 會留著不關機，逾時後指令會叫你去看主控台。

## 權限

### PVE

專用使用者 `lab@pve` 與兩個 token：

- 開班用的 token 只能 clone 範本、管理 `lab` 資源池內的 VM、在一個儲存上配置空間、使用一個 bridge。
- 建範本用的 token 才能寫映像、引用 snippets 與讓節點抓網址。PVE 對 snippets 要求 `Datastore.Allocate`，這個權限也能刪該儲存上的 volume，所以範本建好後建議 `pveum user token remove lab@pve tklab-build`，要重建再開。

`/`、`/vms`、`/nodes` 上什麼都不給，所以碰不到 pool 外的 VM。`tklab init` 直接建立，`--manual` 可印出等價的 `pveum` 指令。需要 PVE 8 以上，因為要 `VM.GuestAgent.Audit`。

`node = "auto"` 會把 VM 輪流放到線上的節點。token 看不到節點記憶體；看得到時會優先放最空的。

### Guacamole

服務帳號只有 `CREATE_USER`、`CREATE_CONNECTION` 與 `CREATE_CONNECTION_GROUP`。它建出來的物件由它自己管理，碰不到別人的。需要 Guacamole 1.5 以上。
