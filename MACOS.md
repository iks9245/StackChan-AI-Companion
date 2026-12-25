# macOS 安裝指南

本目錄是 [DTKJS/StackChan-AI-Companion](https://github.com/DTKJS/StackChan-AI-Companion) 的修改版，加入 macOS 12 或以上版本的電腦端支援。機器人固件沒有改動，Windows 的用法也不變。

> **驗證範圍**：安裝和狀態傳送已在 GitHub 的 macOS 26（Apple Silicon）和 macOS 15（Intel）機器上自動測試，自動開關已在 macOS 15（Intel）上測試。USB 實機連線、藍牙配對和批准提示偵測仍需要用真實的機器人與 App 確認。

## 1. 準備

- M5Stack StackChan **K151**，並已刷入本項目的 Neon 固件（見[第 5 節](#5-刷寫固件)）。
- Xcode 命令行工具：`xcode-select --install`。
- Python 3.9 或以上。使用藍牙或批准提示偵測時需要 3.11 或以上。

## 2. 安裝橋接程式

把整個倉庫放在固定位置，然後在倉庫根目錄執行：

```bash
python3 tools/install-macos.py                              # 只用 USB
python3 tools/install-macos.py --ble                        # 加上藍牙
python3 tools/install-macos.py --approvals                  # 加上「等待批准」偵測
python3 tools/install-macos.py --antigravity                # 同時安裝 Antigravity 插件
```

選項可以一起使用。安裝程式不需要管理員權限，也不會加入登入項目。它會：

- 在 `.build/` 建立獨立的 Python 環境和 `StackChan Bridge.app`；
- 更新 `~/.dsh/stackchan-status.json`，保留你原有的設定，並備份為 `.bak`；
- 使用 `--antigravity` 時，把插件複製到 `~/.gemini/config/plugins/stackchan-antigravity/`。

搬動倉庫或更新代碼後，請再執行一次。

## 3. 連接助手

**Codex（ChatGPT.app）**：在倉庫根目錄執行以下命令，然後在 Codex 的 Hooks 設定中核對並信任它。

```bash
codex plugin marketplace add .
codex plugin add stackchan-codex@stackchan-local
```

找不到 `codex` 時，可改用 `/Applications/ChatGPT.app/Contents/Resources/codex`。

**Antigravity**：用 `--antigravity` 安裝後，完全退出並重新打開 App。

**DeepSeek Harness**：在「插件管理」填入本倉庫 `dsh-plugin` 目錄的絕對路徑，啟用後重新打開 DSH。桌面版和 `dsh web` 都可以使用。

橋接程式會在第一個助手開始工作時自動打開，並在所有助手退出約 3 秒後關閉。只用 Codex 命令行時，請手動啟動：

```bash
.build/venv/bin/python3 -B bridge/bridge.py --port auto
```

## 4. 連接機器人

**USB**：`comPort` 預設為 `auto`，會尋找唯一一個 ESP32-S3 USB 裝置。如果接了多塊 ESP32 開發板，程式不會猜測，請用 `ls /dev/cu.usbmodem*` 查出名稱並填入 `comPort`。

**藍牙**：macOS 不提供藍牙地址，每部 Mac 會給機器人一個自己的識別碼。機器人狀態頁上的 `BT:` 地址在這裡不適用。

1. 執行 `.build/venv/bin/python3 -B bridge/bridge.py --ble-scan`，複製輸出的識別碼。
2. 在 `~/.dsh/stackchan-status.json` 填入 `"bleAddress": "識別碼"`，並把 `transport` 設為 `ble`，或設為 `auto`（USB 優先）。
3. 重新打開助手，允許 StackChan Bridge 使用藍牙。輕觸機器人屏幕打開狀態頁，在 Mac 上輸入 `PAIR PIN`。

**等待批准提示**：這項功能需要「輔助使用」權限。請在「系統設定 → 隱私權與安全性 → 輔助使用」中允許 **StackChan Bridge**，不要授權給 Codex 或 Python。程式只讀取可見按鈕的名稱，不會按下按鈕，也不讀取對話文字。它會要求 App 開啟輔助功能樹，可能略微增加 App 的負擔。不授權時，其他狀態仍可正常顯示。

## 5. 刷寫固件

整片寫入會覆蓋原有固件、設定和配對資料。請先閱讀[固件指南](firmware/README.md)，並完成備份：

```bash
python3 -m venv ~/esptool && ~/esptool/bin/pip install esptool==5.1.0
port=/dev/cu.usbmodem101          # 改為實際名稱
backup=~/K151-private-$(date +%Y%m%d-%H%M%S).bin
~/esptool/bin/python -m esptool --chip esp32s3 --port "$port" flash-id
~/esptool/bin/python -m esptool --chip esp32s3 --port "$port" read-flash 0 0x1000000 "$backup"
stat -f %z "$backup"              # 必須是 16777216
```

確認晶片是 ESP32-S3、Flash 是 16 MiB 而且備份大小正確後，才執行寫入：

```bash
~/esptool/bin/python -m esptool --chip esp32s3 --port "$port" --baud 460800 \
  write-flash 0x0 firmware/images/StackChan-K151-Neon-full.bin
```

## 6. 排查

| 現象 | 檢查方法 |
|---|---|
| 屏幕沒有變化 | 查看 `~/Library/Logs/StackChanBridge.log`。`StackChan not found on USB` 代表沒有找到機器人，請換一條可傳輸資料的線。 |
| 沒有日誌檔 | 橋接程式沒有啟動過。確認 Hooks 已獲信任，並重新執行安裝程式。 |
| 想先試用，不接機器人 | 執行 `.build/venv/bin/python3 -B bridge/bridge.py --preview`，再向助手發出任務。 |
| 沒有出現 `WAITING` | 確認已使用 `--approvals` 安裝並授權。App 重新建置後，需在系統設定中移除舊項目再加入。 |
| 藍牙一直重試 | 確認識別碼來自這部 Mac。更換 Mac 後要重新掃描。 |

設定檔中的 `"autoStartBridge": false` 可以停止三款助手自動打開橋接程式。

## 7. 移除

```bash
python3 tools/install-macos.py --uninstall
```

Codex 和 DSH 插件請在各自的 App 中移除。

## 8. 相對原版的改動

原作者為 **DTKJS**，本修改版沿用[非商業使用許可證 1.0](LICENSE.zh-CN.md)，不得用於商業用途。改動如下：

- 新增 `bridge/macos.py`、`bridge/approval_macos.py`、`tools/install-macos.py`、`tools/macos_launcher.c`、`tests/test_macos.py` 和 GitHub Actions 測試；
- 橋接程式支援在 macOS 偵測 App、尋找 USB、連接藍牙，並修正重新啟動時端口仍被佔用的問題；
- `--bridge-port` 現在優先於設定檔中的 `bridgePort`；
- Codex、Antigravity 和 DSH 插件可在 macOS 上打開橋接程式。
