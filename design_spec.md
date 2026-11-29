# 通信シナリオ制御システム 設計書

## 1. 概要

本システムは、JSONシナリオに従って通信機器との送受信を実行するPythonアプリケーションです。通信方式は、シリアルポートとVector CANoe FDX（UDP）に対応します。シナリオを実行する`controller.py`が設定とシナリオを読み込み、事前検証、通信、ログ出力、子プロセスの終了処理を管理します。

Serial通信では、senderとreceiverを必要な台数だけ子プロセスとして起動します。FDX通信は子プロセスを起動せず、controllerからCANoeへ直接UDP通信します。1つのシナリオ内で複数のsender/receiverを使い、通信方式を組み合わせることができます。

## 2. 全体アーキテクチャ

```mermaid
flowchart LR
    Operator["利用者"]
    CLI["CLI<br/>--profile / --config / --scenario"]
    Config["configs/*.json<br/>機器・通信設定"]
    Scenario["scenarios/**/*.json<br/>実行ステップ"]
    Controller["controller.py<br/>ControlRunner / 検証 / 実行"]
    TCPServer["ReceiverTCPServer<br/>Serial受信通知を受付"]
    Queues["receiver別の受信キュー"]
    Sender["serial/sender.py<br/>Serial sender子プロセス"]
    Receiver["serial/receiver.py<br/>Serial receiver子プロセス"]
    Notifier["ControlNotifier"]
    Serial["シリアルポート"]
    DUT["通信対象機器"]
    FDX["FdxClient<br/>controller内"]
    CANoe["Vector CANoe<br/>FDX UDP endpoint"]
    Logs["実行単位のログフォルダ"]

    Operator --> CLI
    CLI --> Config
    CLI --> Scenario
    Config --> Controller
    Scenario --> Controller

    Controller <-->|"TCP コマンド / 応答"| Sender
    Sender -->|"Serial TX"| Serial
    Serial --> DUT
    DUT --> Serial
    Serial -->|"Serial RX"| Receiver
    Receiver --> Notifier
    Notifier -->|"TCP JSON: name + hex"| TCPServer
    TCPServer --> Queues
    Queues --> Controller

    Controller --> FDX
    FDX <-->|"UDP DataExchange / DataRequest"| CANoe

    Controller --> Logs
    Sender --> Logs
    Receiver --> Logs
    FDX --> Logs
```

### コンポーネントの役割

| コンポーネント | 役割 |
| :--- | :--- |
| `controller.py` | CLI、設定・シナリオの読み込みと検証、ステップ実行、Serial子プロセス管理、FDX UDPクライアント管理、実行ログ管理 |
| `serial/sender.py` | TCPコマンドを受け取り、シリアルポートへテキストまたはファイル内容を送信 |
| `serial/receiver.py` | シリアル受信、設定された改行コード単位の分割、受信ログ記録、controllerへのTCP通知 |
| `serial/line_endings.py` | CR / LF / CRLFのバイト表現、受信データの区切り処理 |
| `fdx.py` | FDX UDPパケットの生成・解析とCANoe向けUDPクライアント |
| `validation.py` | 設定値・シナリオ値の型と範囲の検証 |
| `config_utils.py` | JSON設定の読み込み・マージ、相対パス解決 |
| `logging_utils.py` | ログハンドラーとログフォーマッターの生成 |

FDXのみを使う構成ではSerial用子プロセスとSerial用TCPサーバーは起動しません。Serial receiverが1台以上ある場合にのみ、controller側で`ReceiverTCPServer`を起動します。

## 3. 設定とプロファイル

### 3.1 プロファイル構成

JSON形式の設定ファイルは`configs/`、シナリオファイルは`scenarios/`直下で管理します。プロファイルは`configs/<profile-name>.json`で設定を選び、シナリオは`scenarios/`内から選択します。送信ファイルはJSONファイルとは分けて管理します。

```text
configs/
├── config.json
├── basic-serial.json
└── fdx-template.json
scenarios/
├── scenario.json
├── basic-communication.json
├── wait-for-all.json
└── fdx-system-variables-template.json
send_files/
└── send_commands.txt
```

プロファイルとシナリオを指定して実行します。

```bash
uv run com-test-controller --profile basic-serial --scenario basic-communication.json
```

プロファイル指定時、設定は`configs/<profile-name>.json`から読み込みます。`--scenario`の相対パスは`scenarios/`を基準に解決し、同フォルダー外を指すパスは指定できません。プロファイルを使わず、設定ファイルとシナリオを個別に指定する形式も利用できます。

```bash
uv run com-test-controller --config configs/config.json --scenario scenarios/scenario.json
```

送信ファイルは共通の`send_files/`に配置できます。`send_file.file`の相対パスは、選択したシナリオJSONのあるディレクトリを基準に解決します。`scenarios/`直下のシナリオから`send_files/send_commands.txt`を参照する場合は`../send_files/send_commands.txt`と指定します。

### 3.2 統合設定ファイル

統合設定のルートには`control`、`senders`、`receivers`を指定します。`sender` / `receiver`の単数形および名前をキーにするオブジェクト形式も受け付けます。配列形式では各要素の`name`が必須で、重複名はエラーです。未知の設定キーや不正な型・値は読み込み時にエラーになります。

`control.base_dir`および各sender / receiverの`base_dir`が相対パスの場合は、設定ファイルのあるディレクトリを基準に解決します。`control.base_dir`が`null`の場合も設定ファイルのあるディレクトリを使用します。`log_dir`と`log_file`は各項目の説明に記載した基準ディレクトリから解決します。設定ファイルの時間値はすべてミリ秒（ms）で指定します。

#### `control`

| キー | 既定値 | 説明 |
| :--- | :--- | :--- |
| `base_dir` | `null` | 制御ログと子プロセス起動時の作業ディレクトリの基準 |
| `sender_host` / `sender_port` | `127.0.0.1` / `5000` | 個別senderのTCP接続先が省略された場合の既定値 |
| `control_host` / `control_port` | `127.0.0.1` / `5001` | Serial receiverからの通知を受けるcontroller側TCP待受先 |
| `startup_timeout_ms` | `10000` | Serial senderの起動・接続待ち上限 |
| `shutdown_timeout_ms` | `5000` | 子プロセス終了待ち上限 |
| `connect_timeout_ms` | `3000` | senderへのTCP接続タイムアウト |
| `default_send_timeout_ms` | `30000` | シナリオの送信タイムアウト既定値 |
| `log_dir` | `logs` | 実行ログの親ディレクトリ |
| `log_file` | `controller_log.json` | 制御ログ名。相対パスは`log_dir`基準 |

#### `senders`

各senderは`name`で識別し、`transport`は省略時に`serial`です。Serial senderは`line_ending`を個別に指定でき、receiverと通信する場合は双方の設定を一致させます。FDX senderは`transport: "fdx"`とし、`fdx_host`と`fdx_port`を指定します。FDXの接続先IPアドレスとUDPポートはsenderごとに設定できます。

| キー | 適用先 | 説明 |
| :--- | :--- | :--- |
| `transport` | 全sender | `serial`または`fdx`。既定値は`serial` |
| `base_dir` | 全sender | 相対パス基準。`null`なら設定ファイルのあるディレクトリ |
| `serial_port`, `baudrate` | Serial | シリアルデバイスと通信速度 |
| `serial_timeout_ms`, `write_timeout_ms` | Serial | シリアル読み書きタイムアウト（ミリ秒） |
| `line_ending` | Serial | 送信時の改行コード。`CR`、`LF`、`CRLF`。既定値は`LF` |
| `tcp_host`, `tcp_port` | Serial | controllerから接続するsender TCP待受先 |
| `tcp_backlog`, `tcp_accept_timeout_ms` | Serial | TCP接続待ち行列とacceptタイムアウト（ミリ秒） |
| `chunk_size` | Serial | シリアル送信チャンクサイズ |
| `fdx_host`, `fdx_port` | FDX | CANoeのIPv4アドレスとFDX UDPポート |
| `log_dir`, `log_file` | 全sender | senderログ設定。実行時は実行ログフォルダに集約 |

Serial senderの`tcp_host`と`tcp_port`は省略可能で、`control.sender_host`と`control.sender_port`を使用します。FDX senderでは`fdx_host`と`fdx_port`が必須です。

#### `receivers`

各receiverも`name`で識別し、`transport`は省略時に`serial`です。`base_dir`、`log_dir`、`log_file`は必須です。通信方式ごとの必須項目は次のとおりです。

| キー | 適用先 | 説明 |
| :--- | :--- | :--- |
| `port`, `baudrate`, `timeout_ms` | Serial | シリアルデバイス、通信速度、読み込みタイムアウト（ミリ秒） |
| `line_ending` | Serial | 受信データの区切りコード。`CR`、`LF`、`CRLF`。既定値は`LF` |
| `control_host`, `control_port` | Serial | controller側のTCP通知先 |
| `notify_timeout_ms` | Serial | 通知接続タイムアウト（ミリ秒） |
| `fdx_host`, `fdx_port` | FDX | CANoeのIPv4アドレスとFDX UDPポート |

FDX receiverでは`fdx_host`と`fdx_port`が必須です。Serial専用キーとFDX専用キーは、それぞれ該当する通信方式でのみ必須になります。

#### パスとログ

- sender / receiverの相対`log_dir`は各要素の`base_dir`基準、相対`log_file`は解決後の`log_dir`基準です。
- `send_file.file`はシナリオJSONのディレクトリ基準です。
- 各実行で`control.log_dir/<scenario-stem>_<YYYYMMDDHHMMSS>/`を作成します。制御ログ、Serial sender/receiverログ、FDXデータログをこの実行フォルダにまとめます。

## 4. シナリオ仕様

シナリオJSONのルートは、任意の`name`、任意の`settings`、必須の`steps`配列から構成されます。シナリオは実行前に全体を検証し、通信方式とステップの組み合わせ、必須項目、型、値域、ファイルの存在などを確認します。

| `type` | 必須項目 | 主な任意項目 | 動作 |
| :--- | :--- | :--- | :--- |
| `comment` | なし | `text` | 制御ログにコメントを記録 |
| `send_text` | `text` | `sender`, `repeat`, `interval_ms`, `timeout_ms` | Serial senderへテキストを送り、応答を待つ |
| `send_file` | `file` | `sender`, `encoding`, `timeout_ms` | テキストファイルを指定Serial senderへ送る |
| `start_measurement` | なし | `sender` | CANoeのFDX計測開始コマンドを送る |
| `stop_measurement` | なし | `sender` | CANoeのFDX計測停止コマンドを送る |
| `send_fdx` | `group_id`, `data_hex` | `sender` | FDX DataExchangeをUDP送信する |
| `wait` | `milliseconds` | なし | 中断可能な待機 |
| `wait_for` | `text` | `receiver`, `match`, `timeout_ms`, `on_timeout` | Serial受信キューのテキストを照合する |
| `wait_for_all` | `checks`（receiverとtextを含む2件以上） | `timeout_ms`, `on_timeout` | 複数Serial receiverの条件を共通タイムアウトで同時に照合する |
| `wait_for_fdx` | `group_id`, `data_hex` | `receiver`, `timeout_ms`, `on_timeout` | FDX DataRequestを送り、応答データを照合する |
| `clear_rx` | なし | `receiver` | 指定receiverまたは全receiverの受信キューを消去する |

`send_text` / `send_file`はSerial sender専用、`send_fdx`と計測開始・停止はFDX sender専用です。同様に`wait_for`はSerial receiver専用、`wait_for_fdx`はFDX receiver専用です。対象が複数ある場合は`sender`または`receiver`の指定が必要です。

#### FDX計測・データ例

`configs/fdx-template.json`はCANoe endpointを`127.0.0.1:2809`に設定したFDX用設定例です。`scenarios/fdx-system-variables-template.json`は計測開始・停止に加え、FDX Protocol Manual 第4.4節のByteArray例を送信して応答を確認します。group IDは`7`、payloadは`050000001122334455000000`です。先頭4 bytesが要素数5（uint32 little-endian）、続く8 bytesが配列領域（`11 22 33 44 55 00 00 00`）です。

このアプリケーションはFDX Description XMLを読み込まず、システム変数名とFDX group/payloadの対応も自動生成しません。第4.4節の値をCANoe上で実行するには、FDX Description側でもgroup 7を同じByteArray形式で定義してください。この例は生のFDXデータ交換を示すものであり、特定のシステム変数名への割当てを保証しません。`send_fdx`がデータを送り、`wait_for_fdx`がDataRequestによる同じgroup/payloadの応答を確認します。

次のコマンドで実行します。

```bash
uv run com-test-controller --config configs/fdx-template.json --scenario scenarios/fdx-system-variables-template.json
```

#### 共通設定と値

- `settings.stop_on_error`: ステップ失敗時にシナリオを停止するか。既定値は`true`。
- `settings.default_timeout_ms`: 受信待ちの既定タイムアウト。既定値は`10000`ミリ秒。
- `settings.send_timeout_ms`: `send_text` / `send_file`の既定タイムアウト。省略時は`control.default_send_timeout_ms`を使用。
- `send_text.repeat`: 1以上の整数、既定値は`1`。`interval_ms`は繰り返し間の待ち時間で、既定値は`0`。
- `send_text.timeout_ms` / `send_file.timeout_ms`: 正の数値（ミリ秒）。
- `wait_for.match`: `exact`、`contains`、`regex`のいずれか。既定値は`exact`。
- `wait_for.timeout_ms`: 0以上の数値。`0`の場合も受信キュー内のデータを確認。
- `wait_for_all.checks`: receiverごとの`{"receiver": "...", "text": "...", "match": "exact"}`条件の配列。各receiver名は一意で、すべての条件が一致すると成功します。`timeout_ms`は全receiverで共有する期限です。
- `wait_for_all.timeout_ms`: 0以上の数値。`0`の場合も各receiverの受信キュー内データを確認。
- `wait_for_fdx.timeout_ms`: 正の数値。省略時は`settings.default_timeout_ms`。
- `on_timeout`: `stop`または`continue`。既定値は`stop`。
- `send_fdx` / `wait_for_fdx`の`group_id`は0–65535、`data_hex`は16進数で表す生バイト列です。FDX Descriptionの各システム変数の型、offset、byte orderに合わせてpayloadを構成してください。

複数のSerial receiverをまとめて待つ場合は、次のように指定します。receiverごとの受信データは個別のキューに保持され、すべての条件を同じタイムアウト期限で照合します。

```json
{
  "type": "wait_for_all",
  "checks": [
    {"receiver": "receiver_a", "text": "OK"},
    {"receiver": "receiver_b", "text": "READY", "match": "contains"}
  ],
  "timeout_ms": 10000,
  "on_timeout": "stop"
}
```

実際のFDX payloadサイズと構造はCANoe側FDX Descriptionに合わせます。FDX計測の開始・停止には、それぞれStartMeasurement（`0x0001`）とStopMeasurement（`0x0002`）コマンドを使用します。これらの制御コマンドはpayloadなしでUDP送信され、DataExchangeのような応答ACKは待ちません。システム変数はFDX Descriptionで定義されたgroup IDとpayloadを使って、`send_fdx`で更新し、`wait_for_fdx`で確認します。本アプリはFDX Description XMLを読み込まないため、名前からgroup/payloadを解決する機能はありません。

## 5. 通信プロトコル

### 5.1 ControllerからSerial sender

ControllerはsenderごとにTCP接続を再利用し、UTF-8の1行コマンドを送ります。TCP待受先はsenderの`tcp_host` / `tcp_port`です。senderはシリアル操作をロックで直列化し、各コマンドに対して1行の応答を返します。

| 項目 | 形式 |
| :--- | :--- |
| 要求 | `<command> [args...]\n` |
| 成功応答 | `OK: <message>\n` |
| 失敗応答 | `ERROR: <message>\n` |

`send_text`は`send <text>`、`send_file`は`sendfile <path> [--encoding <name>]`に変換されます。各Serial senderの`line_ending`設定に従い、送信テキストとファイル各行の末尾へ`CR`、`LF`、または`CRLF`を付加します。senderはシリアル書き込みと`flush()`完了後に成功応答を返します。`SenderClient`は送信前に接続状態を確認し、接続エラー時は1回再接続を試します。応答タイムアウト時は実行結果が不明なためコマンドを再送せず、接続を閉じます。

### 5.2 Serial receiverからController

receiverは設定された`line_ending`（`CR`、`LF`、`CRLF`）でシリアル入力を分割し、各行を受信データログに記録します。Controllerへの通知は、receiver名と区切りコードを含む元データの16進表現を含むUTF-8 JSON行です。

```json
{"name":"receiver1","hex":"3132330a"}
```

`ReceiverHandler`はJSONとフィールドを検証し、hexをバイト列に戻してUTF-8（不正バイトは置換）でデコードし、末尾のCR/LFを除去してreceiver別キューに格納します。receiverのTCP notifierは接続を再利用し、通知失敗時に1回再接続して再送します。

### 5.3 ControllerからCANoe FDX

FDX通信はUDPです。`FdxClient`が設定された`fdx_host` / `fdx_port`に接続し、`send_fdx`ではDataExchange（command `0x0005`）、`wait_for_fdx`ではDataRequest（command `0x0006`）を使用します。DataError（`0x0007`）はプロトコルエラーとして扱います。パケット生成・解析は`fdx.py`が担当し、ネットワーク接続先はsender / receiverの設定から渡されます。

UDP送信にはSerial senderのような処理完了応答がないため、`send_fdx`は送信後のACKを待ちません。`wait_for_fdx`はDataRequestを繰り返し、指定group IDの応答データが期待バイト列と一致するまで待機します。

FDXデータグラムはUDPペイロード上限（65,507バイト）を超えられません。このため、16バイトのFDXヘッダーと8バイトのDataExchangeヘッダーを含めた`send_fdx.data_hex`および`wait_for_fdx.data_hex`の最大サイズは65,483バイトで、実行前に検証されます。

## 6. 起動・終了フロー

1. CLI引数を解析します。プロファイル形式では`--profile`と`--scenario`、直接指定形式では`--config`と`--scenario`を使用します。
2. 統合設定を読み込み、ログフォルダとロガーを準備します。
3. シナリオを読み込み、通信方式やステップ、参照ファイルを事前検証します。
4. Serial receiverが存在する場合はcontroller側TCPサーバーを起動します。
5. Serial sender子プロセスを起動し、TCP接続と`ping`応答を確認します。
6. Serial receiver子プロセスを起動し、生存を確認します。
7. シナリオのステップを順に実行します。FDXクライアントは最初の対象ステップで生成します。
8. 成功・失敗・割り込みのいずれの場合も、Serial子プロセス、FDXクライアント、TCPサーバー、一時設定ファイルをクリーンアップします。

`SIGINT` / `SIGTERM`による割り込みでは実行を中断して終了処理を行います。Serial senderは`--server-only`で起動され、子プロセスの停止時にTCPサーバーを終了してシリアルポートを閉じます。receiverは受信ループ終了時に残余バッファをログへ記録し、notifierとシリアルポートを閉じます。

## 7. ログ

各実行でシナリオファイル名と時刻を含むフォルダを`control.log_dir`配下に作成します。`prepare_run_logs()`が制御・sender・receiverのログ先をそのフォルダにまとめ、FDXデータログも同じ実行フォルダに出力します。

| ログ | 内容 |
| :--- | :--- |
| 設定された制御ログファイル名 | JSON配列。各要素にtimestamp、level、messageを記録し、例外時はexceptionも記録。起動・終了、ステップ、送受信、タイムアウト、実行結果を含む |
| sender設定の`log_file`名 | Serial送信データまたはFDX送信payload |
| receiver設定の`log_file`名 | Serial受信データまたはFDX受信payload |

実行ログは`.gitignore`によりGitの追跡対象外です。
