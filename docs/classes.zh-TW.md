# 開班

[English](classes.md) | 繁體中文

## 每位學員拿到什麼

- 一台 VM，`lab-<班名>-<學員>`，tag 是 `lab;class-<班名>;expires-<日期>`。學員在自己的 VM 裡有 sudo，VM 之間是硬體隔離。
- 一個 Guacamole 帳號：有名字的學員用名字，編號的用 `<班名>-<編號>`。
- 兩條連線。`<班名>-<學員> SSH`，以及 `<班名>-<學員> Browser`：RDP 進去就是一個 Firefox 視窗，關掉瀏覽器連線就結束，沒有桌面。

## 班級檔

`create class` 的旗標與 `-f` 互斥。班級檔是 TOML，`students` 給名字、`count` 給人數，二擇一；`[vm]` 蓋過[設定檔](configuration.zh-TW.md)的預設，`[[students_override]]` 再蓋單一學員：

```toml
name = "k8s-101"
expires = 2026-10-20
init_cluster = "default"
students = ["alice", "bob", "carol"]

[vm]
memory = 16384

[[students_override]]
name = "carol"
memory = 32768
init_cluster = "ha"
```

`tklab describe class <班名> -o toml` 會把現有班級倒回這種格式，改個班名就能再開一班。

## 每位學員一個叢集

給了 `--init-cluster`（檔案裡 `init_cluster`），tklab 會在 VM 連上 Guacamole 之後，透過 qemu-guest-agent 以 VM 裡的帳號 `tk` 建一個叢集並執行 `tkctl use` 與 `tkctl verify`。學員一登入就有一個驗證過的叢集，`~/.kube/config` 已指好。沒給就不建叢集。

| 值 | 叢集 |
|---|---|
| `default` | tkctl 的預設，`tkctl create cluster tk8s` |
| tk8s 的 preset 名字，例如 `ha` | `tkctl create cluster tk8s --preset <名字>` |
| 以 `.yaml` 結尾的路徑 | 那份 tk8s 的 `cluster.yaml`，用 `tkctl create cluster -f` 建 |

班級檔頂層的 `init_cluster` 是全班預設，`[[students_override]]` 裡的蓋過單一學員。

**preset。** tklab 自己不認得任何 preset 名字：小寫字母、數字與 `-` 組成的值原樣交出去，打錯的在 VM 裡被 tkctl 拒絕。名單與內容看 [tk8s 的文件](https://github.com/tarokolabs/tk8s#readme)。範本要裝 v2026.12.3 之後的 tk8s，更早的版本旗標叫 `--mode`；範本不對時，名冊的 error 欄會看到 tkctl 的 `unrecognized arguments`。

**檔案。** 檔案裡的路徑相對於班級檔，旗標的路徑相對於目前目錄。tklab 會先確認檔案存在、不超過 60 KiB、`metadata:` 底下直接有一行 `name:`。它用這個名字跑 `use` 與 `verify`，而且沒有 YAML 剖析器；名字和 tkctl 一樣最多 16 字。檔案透過 guest agent 寫到 VM 的 `/var/lib/tklab/cluster.yaml`。

**規格與時間。** `ha`（3 台 control plane、3 台 worker、兩台 router）在預設規格的學員 VM（8 核 24G）從 `create class` 到 ready 約 5 分鐘，verify 後用掉 5.5G 記憶體，不用加規格。同一個 PVE 節點上同時最多建兩個叢集，更多會互搶拉 image 的頻寬而逾時。每個最多等 20 分鐘。

**慢的節點。** 班級檔頂層寫 `wait_scale = 3`，每位學員的 `tkctl` 都會帶 `TK_WAIT_SCALE=3` 執行：tkctl 的每個等待上限（router 開機、apiserver、Cilium、節點 Ready、`verify` 的各項檢查）拉長成三倍，tklab 自己等建置的 20 分鐘也一樣。大班或 PVE 節點很忙時用；任何正數都可以（`2.5` 也行）。範本要裝 tk8s v2026.12.3 之後的版本；沒寫就照 tkctl 的上限。`describe class -o toml` 無法從 VM 讀回這個值，請保留在自己的班級檔裡。

## 名冊

VMID、IP、Guacamole 帳密、VM 的 `student` 密碼與失敗原因寫在 `$XDG_STATE_HOME/tklab/<班名>.csv`（預設 `~/.local/state/…`），權限 0600。`tklab describe class <班名> --roster` 會印出來。

班級已有 VM 但名冊不在時，`create class` 會拒絕，避免建出重複的 VM。

## 失敗後續建

`--parallel N`（預設 5）控制同時建幾台。某位學員失敗時其他人照建，名冊的 `error` 欄寫原因，結束碼 1。把原因排除後**再跑一次同一道 `create class`**：已完成的學員不動，其他的從中斷處接下去：

| 停在哪 | 下一次會做什麼 |
|---|---|
| clone 失敗 | 重新 clone |
| 還在遷移（VM 有 lock），或還在 clone（還沒進 pool，但 VMID 被占用） | 留給再下一次 |
| 已經離開範本節點 | 在原地設定、開機 |
| 還在範本節點 | 先遷移再設定 |
| VM 不見了，或那個 VMID 已經是別台 VM | 重新 clone |
| 沒拿到 IP | 再等一次 |
| Guacamole 沒建好 | 補建 |

clone 的請求送出後沒收到回應時，名冊也會留著 VMID，不會重複 clone。

### 叢集那一步失敗

這種失敗只會記在 `error` 欄，VM 與帳號都留著，重跑同一道 `create class` 只會重做叢集那一步。VM 內的輸出在 `/var/log/tklab-k8s.log`。

重跑時先以現在的值重寫 VM 的 tag，cluster.yaml 也會重新送一次。接著：

- **`init_cluster` 跟上次一樣**（檔案看內容，tag 記著雜湊）：再跑同一道 `tkctl create`，從失敗的那一步接著做。
- **換了值或改了檔案**：先 `tkctl delete cluster` 掉上一次留下的叢集再重建，因為 tkctl 遇到半個舊叢集會接著跑舊拓樸、不套新值。
- **把這位學員的 `init_cluster` 拿掉**：只清掉錯誤與 tag，VM 裡留下什麼不管。
- **換了檔案裡的叢集名字**：舊名字的叢集留在 VM 裡，請自己 `tkctl delete cluster`。

建置期間 VM 裡會持有 `/run/tklab-k8s.lock`。逾時之後，VM 裡的 `tkctl create` 其實還在跑：重跑拿不到這個鎖，就只記「上一次還在跑」不動它。等它結束再重跑。

VM 的 tag 會多一個 `k8s-<值>`（檔案是 `k8s-file-<內容雜湊>`），`describe -o toml` 會把它寫回每位學員的 `[[students_override]]`。來自檔案的只能寫佔位值 `init_cluster = "cluster.yaml"` 加一行註解，請把它指回原本的檔案。

這一步需要開班用的角色有 `VM.GuestAgent.Unrestricted`。舊安裝重跑一次 `tklab init pve` 就會補上。

### clone 或遷移等太久

設了 `pve.clone_storage` 時，clone 與遷移的等待上限依範本磁碟大小算：每 GiB 30 秒、最少 15 分鐘。等不到時 PVE 那邊的工作照常做完。名冊寫 `clone: still running` 或 `migrate: still running`（這一輪結束碼仍是 1），之後再跑一次 `create class` 就會接著設定，不會重 clone。

- 名冊寫某台 VM 有 lock，但 PVE 上其實沒有工作在跑：照訊息在節點上執行 `qm unlock <VMID>`。
- 一直顯示「not in the pool yet」：先用 `qm config <VMID>` 確認是這位學員的 VM，再依訊息 `qm destroy`。

`create class` 對 PVE API 的查詢（GET）遇到連線中斷、596、502、503 會自動重試三次，間隔 2、4、8 秒。

## 刪除班級

`tklab delete class <班名>` 刪一班。`tklab delete class --expired` 刪掉所有過了到期日的班。

## 改名的選項

舊的 `--k8s` 與 `k8s = true` 已改名為 `--init-cluster default` 與 `init_cluster = "default"`。
