# 通信シナリオ制御システム 設計書

## 1. 概要

本システムは、JSONシナリオに従って通信機器との送受信を実行するPythonアプリケーションです。通信方式は、シリアルポートとVector CANoe FDX（UDP/TCP、IPv4/IPv6）に対応します。

実行時の中心となる`ControlRunner`（`controller.py`）は、設定・シナリオの読み込み後、シナリオの事前検証、Serial sender/receiver子プロセスの起動・終了、Serial受信通知の管理、ステップ実行、実行ログ管理を統括します。FDXのステップ実行とFDXクライアント／データログの管理は`FdxScenarioRunner`（`fdx_scenario_runner.py`）へ委譲します。設定の解析・正規化は`controller_config.py`、シナリオの検証・正規化は`scenario_validation.py`が担当します。

Serial通信では、senderとreceiverを必要な台数だけ子プロセスとして起動します。FDX通信では子プロセスを起動せず、controllerプロセス内の`FdxClient`からCANoeへ直接通信します。FDX Description XMLを設定すると、DataGroupの項目名を指定したpayload生成・応答照合ができます。1つのシナリオ内で複数のsender/receiverを使い、SerialとFDXを組み合わせることができます。

## 2. 全体アーキテクチャ

```mermaid
flowchart LR
    Operator["利用者"]
    CLI["CLI<br/>--profile / --config / --scenario"]
    Config["configs/*.json"]
    Scenario["scenarios/**/*.json"]
    Controller["controller.py<br/>ControlRunner"]
    ConfigLoader["controller_config.py<br/>ControlConfig"]
    Validator["scenario_validation.py<br/>事前検証・正規化"]
    Process["process_manager.py"]
    SenderClient["sender_client.py<br/>SenderClient"]
    Notify["receiver_notifications.py<br/>ReceiverTCPServer"]
    Queues["receiver別の受信キュー"]
    FdxRunner["fdx_scenario_runner.py<br/>FdxScenarioRunner"]
    Sender["serial/sender.py<br/>Serial sender子プロセス"]
    Receiver["serial/receiver.py<br/>Serial receiver子プロセス"]
    Serial["シリアルポート"]
    DUT["通信対象機器"]
    Fdx["fdx.py<br/>FdxClient"]
    Description["fdx_description.py<br/>FDX Description"]
    CANoe["Vector CANoe<br/>FDX UDP/TCP endpoint"]
    Logs["実行単位のログフォルダ"]

    Operator --> CLI
    CLI --> Config
    CLI --> Scenario
    Config --> ConfigLoader --> Controller
    Scenario --> Validator --> Controller

    Controller --> Process
    Controller <-->|"TCP command / response"| SenderClient
    SenderClient <-->|"TCP"| Sender
    Sender -->|"Serial TX"| Serial
    Serial --> DUT
    DUT --> Serial
    Serial -->|"Serial RX"| Receiver
    Receiver -->|"TCP JSON: name + hex"| Notify
    Notify --> Queues
    Queues --> Controller

    Controller --> FdxRunner
    FdxRunner --> Fdx
    FdxRunner --> Description
    Fdx <-->|"FDX UDP/TCP"| CANoe

    Controller --> Logs
    Sender --> Logs
    Receiver --> Logs
    FdxRunner --> Logs
```

### 2.1 コンポーネントの役割

| コンポーネント | 役割 |
| :--- | :--- |
| `controller.py` | CLI、`ControlRunner`によるシナリオ実行統括、Serial子プロセスの起動・終了、Serial受信キュー管理、Serial系ステップ実行、FDX実行処理への委譲、実行全体のクリーンアップ |
| `controller_config.py` | 統合設定JSONの読み込み・検証・正規化。`ControlConfig` dataclassとsender/receiver別設定を構築 |
| `scenario_validation.py` | シナリオJSONの読み込み、ステップ・通信方式・参照先・値域の事前検証、実行用データの正規化 |
| `fdx_scenario_runner.py` | FDXステップの実行、sender/receiver endpointごとの`FdxClient`管理、FDXデータログの設定・解放 |
| `process_manager.py` | Serial sender/receiver子プロセスの起動・停止、一時設定JSONの作成 |
| `sender_client.py` | ControllerからSerial senderへTCP接続し、コマンド送信と応答受信を行う。接続再利用・再接続・タイムアウトを管理 |
| `receiver_notifications.py` | Serial receiverからのTCP JSON通知を受信・検証し、receiver別キューへ格納 |
| `controller_logging.py` | 実行単位ログフォルダの作成、制御・sender・receiverのログ先設定、制御ロガーの初期化 |
| `config_utils.py` | JSONオブジェクト読み込み、設定値のマージ、パス解決、ログパス解決 |
| `validation.py` | 文字列・真偽値・整数・数値の共通検証 |
| `fdx.py` | FDXコマンド／データグラムの生成・解析、UDP/TCPおよびIPv4/IPv6対応の`FdxClient` |
| `fdx_description.py` | FDX Description XMLの解析、DataGroup/field定義の保持、field値の正規化、payloadのencode/decode |
| `serial/sender.py` | TCPコマンドを受け取り、シリアルポートへテキストまたはファイル内容を送信 |
| `serial/receiver.py` | シリアル受信、設定された改行コード単位の分割、受信ログ記録、controllerへのTCP通知 |
| `serial/line_endings.py` | CR / LF / CRLFの検証・バイト表現・受信データ分割 |
| `time_utils.py` | ミリ秒から秒への変換と単調時計によるミリ秒時刻の取得 |
| `logging_utils.py` | ロガーハンドラー、テキスト／JSONログフォーマッターの生成 |

### 2.2 実行時の責務分担

- `ControlRunner`はシナリオ全体の実行順序とライフサイクルを管理します。FDX固有のパケット生成・応答解析は直接実装せず、`FdxScenarioRunner`へ委譲します。
- `FdxScenarioRunner`はFDX sender/receiver設定を使ってendpointごとに`FdxClient`を遅延生成し、シナリオ終了時にクライアントとFDXデータログを解放します。
- `scenario_validation.py`は実行前に全ステップを検証します。FDX named fieldについては値の正規化結果をシナリオの実行用コピーに保持し、実行時のencode処理で再度入力値の正規化を行わない構成です。
- `controller_config.py`は統合設定を読み込み、sender/receiverを名前で引ける辞書へ正規化します。子プロセスへ渡す設定は実行時に一時JSONとして書き出します。
- Serial sender/receiverだけが子プロセスです。FDX sender/receiverはCANoe側endpointを表す設定上の論理endpointであり、Serial用子プロセスを起動しません。
- Serial receiverが1台以上ある場合にのみ、controller側で`ReceiverTCPServer`を起動します。FDX receiverだけの構成ではSerial受信通知用TCPサーバーを起動しません。

### 2.3 主な依存関係

```text
CLI (__init__.py)
  └─ controller.py
       ├─ controller_config.py
       │    ├─ config_utils.py
       │    ├─ validation.py
       │    └─ fdx_description.py
       ├─ scenario_validation.py
       │    ├─ validation.py
       │    ├─ fdx.py
       │    └─ fdx_description.py
       ├─ sender_client.py
       ├─ receiver_notifications.py
       ├─ process_manager.py
       ├─ controller_logging.py
       └─ fdx_scenario_runner.py
            ├─ fdx.py
            └─ fdx_description.py

serial/sender.py ─┬─ config_utils.py
                  ├─ validation.py
                  ├─ serial/line_endings.py
                  └─ logging_utils.py

serial/receiver.py ┬─ config_utils.py
                   ├─ validation.py
                   ├─ serial/line_endings.py
                   └─ logging_utils.py
```

上記は主要な実行依存を示します。`controller.py`と`fdx_scenario_runner.py`の間はcontrollerからFDX実行機能を呼び出す方向です。Serial子プロセス側はcontrollerの内部クラスに依存せず、独立したCLIエントリーポイントからも起動できます。

### 2.4 リポジトリ構成

```text
com-test-controller/
├── configs/                 # 統合設定プロファイル
├── scenarios/               # JSONシナリオ
├── send_files/              # send_fileで使用する送信ファイル
├── src/com_test_controller/
│   ├── controller.py
│   ├── controller_config.py
│   ├── controller_logging.py
│   ├── scenario_validation.py
│   ├── fdx_scenario_runner.py
│   ├── fdx.py
│   ├── fdx_description.py
│   ├── sender_client.py
│   ├── receiver_notifications.py
│   ├── process_manager.py
│   ├── config_utils.py
│   ├── validation.py
│   ├── time_utils.py
│   ├── logging_utils.py
│   └── serial/
│       ├── sender.py
│       ├── receiver.py
│       └── line_endings.py
└── tests/
    ├── fixtures/            # テスト専用FDX XML/JSON
    └── test_*.py
```

### 2.5 テスト構成

現在のテストは、設定読み込み・プロファイル選択、共通設定／パス解決、数値検証、タイムアウト単位、Serial改行コード、複数receiver待機、FDXパケット、FDX Description、FDXシナリオ連携、ログフォーマットを対象とします。FDX Descriptionのテスト用XMLは`tests/fixtures/fdx-description-test.xml`に配置されています。

主なテストファイル：

| テストファイル | 主な確認対象 |
| :--- | :--- |
| `test_profiles.py` | `--profile`と直接`--config`指定、scenario path制限、送信ファイルの相対パス |
| `test_config_utils.py` | JSON読み込み、パス解決、ログパス、設定マージ |
| `test_config_loading.py` | sender/receiver通常設定と正規化済み設定の読み込み |
| `test_validation.py` | 整数・数値、有限値、境界値、負数許可、型の検証 |
| `test_timeout_units.py` | 設定値をmsで保持し、socket/process/serial API境界で秒へ変換すること |
| `test_serial_line_endings.py` | CR/LF/CRLFの送信・受信分割 |
| `test_wait_for_all.py` | receiver別キューの同時照合、共通timeout |
| `test_fdx.py` | FDXコマンド、データグラム、UDP/TCP、IPv4/IPv6、応答解析 |
| `test_fdx_description.py` | XML解析、field正規化、encode/decode、bytearray、byte order |
| `test_fdx_controller.py` | FDXシナリオ事前検証と実行の連携 |
| `test_common.py` | ログ時刻のミリ秒表記 |

## 3. 設定とプロファイル

### 3.1 プロファイル構成

JSON形式の設定ファイルは`configs/`、シナリオファイルは`scenarios/`直下で管理します。プロファイルは`configs/<profile-name>.json`で設定を選び、シナリオは`scenarios/`内から選択します。送信ファイルはJSONファイルとは分けて管理します。

```text
configs/
├── config.json
└── basic-serial.json
scenarios/
├── scenario.json
├── basic-communication.json
└── wait-for-all.json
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

各senderは`name`で識別し、`transport`は省略時に`serial`です。Serial senderは`line_ending`を個別に指定でき、receiverと通信する場合は双方の設定を一致させます。FDX senderは`transport: "fdx"`とし、`fdx_host`と`fdx_port`を指定します。FDXの接続先IPアドレス、ポート、プロトコル（UDP/TCP）、byte orderはsenderごとに設定できます。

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
| `fdx_host`, `fdx_port` | FDX | CANoeのIPアドレスとFDXポート。IPv4 / IPv6 addressを指定可能 |
| `fdx_transport` | FDX | FDX通信方式。`udp`（既定）または`tcp` |
| `fdx_byte_order` | FDX | FDX数値フィールドのbyte order。`little`（既定）または`big` |
| `fdx_address_family` | FDX | IP family。`auto`（既定）、`ipv4`、`ipv6`。IPv6 literalは`auto`でもIPv6を選択 |
| `fdx_description` | FDX | 任意。DataGroupの項目定義XML。相対パスは設定ファイルのディレクトリ基準 |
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
| `fdx_host`, `fdx_port` | FDX | CANoeのIPアドレスとFDXポート。IPv4 / IPv6 addressを指定可能 |
| `fdx_transport` | FDX | FDX通信方式。`udp`（既定）または`tcp` |
| `fdx_byte_order` | FDX | FDX数値フィールドのbyte order。`little`（既定）または`big` |
| `fdx_address_family` | FDX | IP family。`auto`（既定）、`ipv4`、`ipv6` |
| `fdx_description` | FDX | 任意。DataGroupの項目定義XML。相対パスは設定ファイルのディレクトリ基準 |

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
| `send_fdx` | `group_id`, `data_hex` | `sender` | 生payloadのFDX DataExchangeを送信する |
| `send_fdx_fields` | `group_id`, `values` | `sender` | FDX Descriptionの項目名・型・offsetに従いDataExchangeを生成する |
| `send_fdx_commands` | `commands` | `sender` | 複数のFDXコマンドを1つのデータグラムで送る |
| `call_fdx_function` | `function_id`, `request_id` | `sender`, `data_hex`, `expected_data_hex`, `one_way`, `timeout_ms` | FDX function callを送り、request IDに対応する応答またはエラーを待つ |
| `wait` | `milliseconds` | なし | 中断可能な待機 |
| `wait_for` | `text` | `receiver`, `match`, `timeout_ms`, `on_timeout` | Serial受信キューのテキストを照合する |
| `wait_for_all` | `checks`（receiverとtextを含む2件以上） | `timeout_ms`, `on_timeout` | 複数Serial receiverの条件を共通タイムアウトで同時に照合する |
| `wait_for_fdx` | `group_id`, `data_hex` | `receiver`, `timeout_ms`, `on_timeout` | FDX DataRequestを送り、応答データを照合する |
| `wait_for_fdx_fields` | `group_id`, `expected` | `receiver`, `timeout_ms`, `on_timeout` | DataRequestを繰り返し、FDX Descriptionでdecodeした指定fieldを照合する |
| `wait_for_fdx_stream` | `group_id`, `data_hex` | `sender`, `timeout_ms`, `on_timeout` | DataRequestを送らず、FreeRunningの非同期データを待つ |
| `request_fdx_status` | なし | `sender`, `timeout_ms` | StatusRequestを送り、計測状態とCANoe時刻を取得する |
| `clear_rx` | なし | `receiver` | 指定receiverまたは全receiverの受信キューを消去する |

`send_text` / `send_file`はSerial sender専用、`send_fdx`、`send_fdx_fields`、`send_fdx_commands`、`call_fdx_function`と計測開始・停止はFDX sender専用です。同様に`wait_for`はSerial receiver専用、`wait_for_fdx` / `wait_for_fdx_fields`はFDX receiver専用、`wait_for_fdx_stream`と`request_fdx_status`はFDX sender専用です。名前付きfieldの各ステップには、対象endpointの`fdx_description`設定が必要です。対象が複数ある場合は`sender`または`receiver`の指定が必要です。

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
- `send_fdx_fields.values`: 対象DataGroupに定義された全fieldを指定します。未知・未指定field、型と値域の不一致は実行前にエラーになります。整数・浮動小数点型と`bytearray`を扱えます。`bytearray`値は16進文字列です。
- `wait_for_fdx_fields.expected`: 対象DataGroupのfieldの一部または全部を指定できます。応答payloadをfield単位でdecodeし、指定値がすべて一致するまでDataRequestを再送します。
- `fdx_description`のbytearray itemは、FDX Description上のitem size/offsetに加え、FDX byte orderの4-byte配列長とデータ、必要なpaddingを自動で処理します。
- `wait_for_fdx_stream.timeout_ms` / `request_fdx_status.timeout_ms` / `call_fdx_function.timeout_ms`: 正の数値。省略時は`settings.default_timeout_ms`。
- `send_fdx_commands.commands`: command object配列。`data_exchange`（`group_id`, `data_hex`）、`data_request`（`group_id`）、`key`（`key_code`）、`free_running_request`（`group_id`, `flags`, `cycle_time_ns`, `first_duration_ns`）、`free_running_cancel`（`group_id`）、`status_request`、`increment_time`（`timestep_ns`）、`start_measurement`、`stop_measurement`を指定できます。コマンドは1つのFDXデータグラムにまとめられます。
- `call_fdx_function.data_hex`: FDX Descriptionが定めるserialized input parameter bytes。省略時は空データです。`request_id`は応答と要求を対応付ける16-bit値です。`expected_data_hex`を指定すると返却payloadを照合し、`one_way: true`では応答を待ちません。
- `wait_for_fdx_stream`: FreeRunningRequestの送信後、同じsender endpointに届くデータを待ちます。DataRequestは送信しません。
- `request_fdx_status`: `Status`応答の計測状態（`not_running`、`pre_start`、`running`、`stop`）と時刻をログに記録します。
- `on_timeout`: `stop`または`continue`。既定値は`stop`。
- `send_fdx` / `wait_for_fdx`の`group_id`は0–65535、`data_hex`は16進数で表す生バイト列です。FDX Descriptionを使う場合は`send_fdx_fields` / `wait_for_fdx_fields`を使い、field IDを指定できます。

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

FDXデータグラムに複数コマンドを含め、FreeRunningの受信データやfunction call応答を扱う例です。

```json
[
  {
    "type": "send_fdx_commands",
    "sender": "canoe",
    "commands": [
      {"type": "data_exchange", "group_id": 12, "data_hex": "01020304"},
      {"type": "data_request", "group_id": 13},
      {
        "type": "free_running_request",
        "group_id": 13,
        "flags": 4,
        "cycle_time_ns": 1000000,
        "first_duration_ns": 0
      }
    ]
  },
  {
    "type": "wait_for_fdx_stream",
    "sender": "canoe",
    "group_id": 13,
    "data_hex": "05060708",
    "timeout_ms": 5000
  },
  {"type": "request_fdx_status", "sender": "canoe"},
  {
    "type": "call_fdx_function",
    "sender": "canoe",
    "function_id": 1,
    "request_id": 17,
    "data_hex": "0100000002000000",
    "expected_data_hex": "03000000"
  }
]
```

FDX Description XMLは設定された場合に読み込み、対応する標準数値型とbytearrayのDataGroup fieldを変換します。XML内の`signal` / `sysvar` / `frame`の参照名自体を実行時にCANoeへ問い合わせたり、XMLにない型を推測したりはしません。

## 5. 通信プロトコル

### 5.1 ControllerからSerial sender

`SenderClient`はsenderごとにTCP接続を再利用し、UTF-8の1行コマンドを送ります。TCP待受先はsenderの`tcp_host` / `tcp_port`です。senderはシリアル操作をロックで直列化し、各コマンドに対して1行の応答を返します。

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

### 5.3 ControllerとCANoe間のFDX

FDXはCANoeの[FDX Protocol Manual](https://help.vector.com/CANoe/19.3/ja/Help/CANoe.htm)に従い、UDPまたはTCP、IPv4またはIPv6で通信します。既定のプロトコルはFDX 2.1で、`fdx_transport`でUDP/TCP、`fdx_address_family`でIP family、`fdx_byte_order`で数値フィールドのbyte orderを指定します。データグラムは16-byte headerと1つ以上のcommandsから構成されます。ヘッダーのprotocol flag bit 0はbyte orderを示し、UDP時はsequence number、TCP時はdatagram lengthを格納します。

`send_fdx`はDataExchange（`0x0005`）を送信し、`wait_for_fdx`はDataRequest（`0x0006`）を送って指定group IDのDataExchange応答を照合します。`send_fdx_commands`はDataExchangeとDataRequestなど複数のコマンドを1データグラムに含められます。`call_fdx_function`はFunctionCall（`0x000C`）のrequest IDに対応する応答を待ち、FunctionCallError、DataError、SequenceNumberErrorはエラーコードや期待番号とともに報告します。Key（`0x0003`）、FreeRunningRequest / Cancel（`0x0008` / `0x0009`）、StatusRequest / Status（`0x000A` / `0x0004`）、IncrementTime（`0x0011`）も扱います。FreeRunningデータは`wait_for_fdx_stream`で要求コマンドなしに受信します。

UDP/IPv4とUDP/IPv6の最大payload長はそれぞれ65,507 bytes、65,527 bytes、TCPの最大FDX datagram長は65,535 bytesです。このためDataExchangeデータの最大サイズはUDP/IPv4で65,483 bytes、UDP/IPv6で65,503 bytes、TCPで65,511 bytesです。設定されたtransportとIP familyに応じて実行前に検証します。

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


## 8. 実装上の補足・仕様の読み方

- 本書はこのリポジトリに含まれる実装を説明する設計書です。将来構想や未実装機能を含める場合は、実装済み仕様と区別して記載します。
- 設定値の時間単位は原則ミリ秒（`*_ms`）です。socket、subprocess、pySerialなど秒単位を受け取るAPIへ渡す境界で秒へ変換します。
- `README.md`は現時点で内容が空のため、利用者向けの起動手順・前提条件は本書と`pyproject.toml`、設定・シナリオサンプルを参照してください。
- `pyproject.toml`ではPython 3.11以上、実行時依存として`pyserial>=3.5`、開発依存として`pytest>=8.0`を定義しています。CLI entry pointは`com-test-controller`、`com-test-controller-sender`、`com-test-controller-receiver`です。
- テスト実行時はプロジェクト環境を使い、依存関係を同期したうえで`uv run pytest`を実行します。OSのシリアルデバイスやCANoe実機を必要とする統合確認と、モック／fixtureで完結する単体テストは区別します。
