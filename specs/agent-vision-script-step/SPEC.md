# Agent Vision — Script Step（workflow 任意節點注入 custom script）

狀態：IMPLEMENTED + LIVE SMOKE PASSED（2026-12-01；commits c74aa7a、a60ad80。
VM 全套 472 passed／8 既有環境失敗與基線一致。NB 實機 smoke：Settings 捲動
workflow（script-only step）以真子行程＋SDK raw swipe 執行，build offline_pass
wf_9263b242… → qualify preflight_pass → run completed → legacy_proof OK。
release v0.3.2 cutover 待續）
實作修正兩點：①script step 的 PASS annotation 必須落在 destination state 的
定義 snapshot event 上，且 script step 兩端 state 的定義幀納入 path 幀集合供
guard cross-check（否則 script-only workflow 過不了 state-marker 檢查）。
②SDK 走 raw platform 層：service 層 API（ObservationService/ActionService）
會 claim device，而 runtime 執行期間已持有 claim，子行程用 service 層必死鎖；
SDK 只用 platform 原語＋唯讀 store 存取。Script step v1 僅 legacy runtime
可 lifecycle 註冊（verify_proof 的 portable/strict 分支明示拒絕）。
動機：戰鬥這類需要狀態機的段落無法用固定 click/swipe 序列錄製重播。
架構定案＝workflow（確定性 UI 鏈）＋ script step（戰鬥狀態機），兩者以 state guard 銜接。

## 現況（查證 2026-12-01，v0.3.1 / 210766b）
- Builder（vision_app/workflow.py）只編譯 `click_unique_template` 與
  `swipe_unique_template` 兩種 action kind；step 必綁 recorded session events。
- Runtime（vision_app/runtime.py `_interpret`）對未知 kind 丟 UNSUPPORTED_ACTION。
- Phase 3 SPEC 明文排除 arbitrary scripts。無任何 hook/plugin 機制。

## 設計

### 1. 新 step kind：`script`
Plan 新增 step 形式（不消耗 session action events，只需 annotation PASS 背書意圖）：

```json
{"type": "script", "from": "<state>", "to": "<state>",
 "script": {"name": "czn-combat", "sha256": "<64hex>", "timeout_seconds": 600},
 "annotation_id": "ann_..."}
```

Builder 編譯產物：

```json
{"id": "step_N", "from": ..., "to": ...,
 "action": {"kind": "script", "script_sha256": ..., "name": ...,
            "timeout_seconds": ...},
 "postcondition": {"kind": "state_guard", "state_id": "<to>", "timeout_seconds": ...},
 "on_failure": "stop_and_return_to_agent", "max_attempts": 1,
 "provenance": {"script": true, "annotation_id": ...}}
```

- Script 本體存 store `scripts/<sha256>.py`（內容定址、不可變，與 template 同紀律）；
  以新工具/CLI 寫入（`vision_script_put` 或 CLI `script put`），definition 只引 sha256。
- 改 script ＝換 sha256 重 build；錄製證據（session events）完全不動 → 不需重錄。
  插入節點 ＝改 plan（在任意 from/to 之間加一 step）重 build；仍需 qualify 才可
  lifecycle register（與既有紀律一致）。

### 2. Runtime 執行
`_interpret` 在 target-find 之前依 kind 分流：
- click/swipe：現行路徑不變。
- script：跳過 `_target`/ref；組 context JSON 經 stdin 傳給子行程：
  `{device, profile, store_dir, pre_frame_id, step_id, run_id, deadline}`。
  子行程以平台 primitives 函式庫（import vision_app 的 snapshot/find/click/swipe/
  wait + OCR 模組）自行驅動裝置，結束時 stdout 回 JSON：
  `{status: "completed"|"needs_agent"|"failed", detail: {...}}`。
- 子行程逾 timeout 強制結束 → step 失敗（run needs_agent），不卡死主流程。
- Script 回 completed 後，仍走既有 postcondition 迴圈：destination state guard
  以 template 驗證（script 不能自稱成功矇混過關）；guard 不過 → POSTCONDITION_TIMEOUT。
- Proof：definition_core.verify_proof 加 script 分支——receipt 須含 script sha256、
  exit status 與 result JSON 摘要。

### 3. Script 執行環境契約
- 語言：Python 3（與平台同 venv）；入口 `main(ctx) -> dict` 或 argv/stdin 模式擇一，
  定版取 stdin/stdout JSON（語言無關、隔離乾淨）。
- 可用能力（script-side SDK）：snapshot/crop、template find、click、swipe、wait、
  OCR（數字/文字；平台本體不內建 OCR 引擎，由 script 模組提供——見下「辨識層」）。
- 禁止：script 不得改 store 內其他 workflow/lifecycle 資料；只能寫自己的
  artifacts 區（`runs/<run_id>/script_artifacts/`）與未知區塊截圖區。

### 4. 戰鬥狀態機（script 內部，本 spec 只定介面，細節另立 combat spec）
迴圈：capture → parse（AP、手牌費用/身分、我方 HP、敵 HP/意圖，OCR+template）
→ decide（權重：卡牌資訊、零閃/神閃只影響權重不卡流程）→ act（拖牌＋preview 驗證）
→ verify（HP/AP 變化）。辨識失敗的區塊 → crop 存
`script_artifacts/unknown/<ts>_<region>.png` ＋ log，流程降級續行（跳過該卡/結束回合），
不阻塞；截圖供事後（agent）補辨識規則。

## 相容性
- MCP tool schema/descriptions 凍結（test_tools_are_additive_with_frozen_schemas）：
  plan 為 free-form JSON 引數，新增 step 形式不動 schema；script_put 若需新 tool
  必須 additive（新名、不改舊 description）。
- 既有 workflow bundle 不受影響（新 kind 只出現在新 build）。

## 實作順序
1. Builder：plan script step 解析＋編譯＋離線驗證（含負面測試）。
2. Runtime：script 分流＋子行程 runner＋timeout/結果契約。
3. definition_core：verify_proof script 分支。
4. CLI/script_put 寫入通道＋SDK 函式庫（primitives 薄封裝＋OCR 介面）。
5. 全套測試綠（基線 459 passed / 8 既有環境失敗不變）→ 實機 smoke
   （無害 script：截圖＋回報狀態）→ release v0.3.2 cutover。
6. 其後：巴哈姆特戰鬥觀念研究 → 戰鬥狀態機＋辨識模組 spec 與實作。
