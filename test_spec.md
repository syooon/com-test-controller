# テスト仕様書

## 1. 目的と実行環境

この文書は、`tests/`にある自動テストの対象範囲、実行方法、未検証範囲を説明します。テストランナーに`pytest`を使用し、既存の`unittest.TestCase`形式のテストもpytestから実行します。

- Python 3.11以上（`.python-version`は3.12）
- `uv run`でプロジェクト依存関係（`pyserial`）とdev依存関係（`pytest`）を含む環境を使用

## 2. 実行方法

全テストを実行します。

```bash
uv run pytest -v
```

特定ファイルだけ実行する場合:

```bash
uv run pytest tests/test_validation.py -v
```

構文チェックも行う場合:

```bash
uv run python -m compileall -q src tests
```

成功時、pytestの最後に成功件数が表示されます。テスト件数は追加・変更に応じて変わります。収集されるテスト数だけを確認する場合は次を実行します。

```bash
uv run pytest --collect-only -q
```

現在の収集数は111件です（下記の一覧は`pytest`が収集する件数で、`@pytest.mark.parametrize`の各ケースを1件として数えます。`unittest`の`subTest`は親テスト1件として数えます）。

## 3. テスト一覧

| ファイル | テスト数 | 検証内容 |
| :--- | ---: | :--- |
| `tests/test_common.py` | 1 | console / fileログの日時が`秒.ミリ秒`形式で一度だけ出力されること |
| `tests/test_config_loading.py` | 3 | Serial sender / receiverの通常ロード（`load_config`）と正規化済みロード（`load_normalized_config`）が同じ実行時設定を生成すること、controllerが生成するSerial子プロセス用設定を既定値の再適用なしで読み込めること |
| `tests/test_config_utils.py` | 9 | 相対・絶対・空パスの解決、`log_dir`基準のログパス解決、`read_json_object`の相対パス解決（明示指定はカレントディレクトリ、既定はスクリプトディレクトリ）、ファイル未存在・JSON構文エラー・ルートがobjectでない場合・権限エラーでのパス付きエラー、`merge_json_config`の既定値適用と未知キー拒否 |
| `tests/test_fdx.py` | 16 | FDX 2.1ヘッダー、複数コマンド、big endianのbyte order、DataExchange / DataRequest、計測開始・停止（payloadなし）、Key・FreeRunning・IncrementTime command、Status / DataErrorの応答解析、不正signature・空datagram・不正commandの拒否、UDP/TCPのデータ上限、IPv4 UDP最大payload、IPv6 datagram上限とIPv6 loopback、TCPのdatagram長framing、`request_data`のミリ秒→秒変換とグループ照合・CANoe DataErrorの報告、FunctionCallのrequest ID照合 |
| `tests/test_fdx_description.py` | 12 | テスト専用FDX Description XMLを使ったgroup・field情報取得、数値fieldのencode/decode、bytearrayのsize prefixとpadding、数値境界値の正規化（入力を変更しないこと、正規化済み値で冪等であること、`encode_group`で正規化が1回だけ行われること）、不正な型・値域の拒否、big endianでの値と配列長のbyte order、未指定・未知・値域外field・不正なbytearray・payloadサイズ不一致の拒否、XML構文エラー、ファイル未存在時の`FileNotFoundError` |
| `tests/test_fdx_controller.py` | 4 | テスト専用設定の相対XMLパス解決とシナリオ検証、シナリオ検証時にFDX payloadのencodeやパケット構築を行わず、シナリオ入力を変更しないこと、およびControllerシナリオからFDX計測制御、複数コマンドdatagram、FreeRunning受信、StatusRequest、FunctionCall応答、DataExchange / DataRequestまでをローカルUDPモックで統合検証（TCP用データ上限も検証）、名前付きfieldの送信と応答のdecode照合 |
| `tests/test_profiles.py` | 5 | プロファイルとシナリオのパス解決、既存の明示パス指定、プロファイル外パスの拒否、`basic-serial`設定・シナリオ検証、`send_file.file`のシナリオ基準解決 |
| `tests/test_serial_line_endings.py` | 7 | Serial senderの送信改行、ファイル送信改行、receiverの分割、設定値の検証と既定値（controller設定でのendpointごとの指定・既定`LF`・未対応値の拒否を含む） |
| `tests/test_timeout_units.py` | 16 | `ControlConfig`がcontrollerタイムアウトをミリ秒単位で保持し、ソケット・送信・起動待ち・子プロセス終了の各境界で秒へ変換すること（`SenderClient`の接続・要求、sender起動待ち、シナリオの`send_text` / `send_file`のタイムアウト受け渡し、子プロセス停止を含む）、sender / receiver設定のミリ秒保持とSerial・TCP境界での秒変換、receiver通知のソケット境界での変換、sender単体設定パスの必須化 |
| `tests/test_validation.py` | 34 | `require_number` / `require_int`の型、境界値、負数許可、非有限値、不正入力の検証（parametrizeの各ケースを含む） |
| `tests/test_wait_for_all.py` | 4 | 複数Serial receiverの条件を1つの共通期限で待ち、待機前にキューへ到着済みのデータを照合すること、未一致時のタイムアウト、receiver重複拒否と後続stepの検証 |
| 合計 | 111 | |

## 4. テストの分離と副作用

- FDX統合テストは`127.0.0.1`の一時UDPポートを使い、CANoeや実ネットワークを必要としません。
- IPv6 loopbackテストは`::1`を使用し、`::1`へのbindに失敗した場合はskipします。ただし、実行環境がIPv6ソケットの作成自体をサポートしない場合（`socket.socket(AF_INET6, ...)`が`OSError: Address family not supported by protocol`を送出する環境）はskipされず失敗します。この場合は環境のIPv6対応を確認してください。FDX Descriptionの自動テストは`tests/fixtures/`内の独自テストデータを使い、外部サンプルの配置や実機FDX通信を必要としません。
- `wait_for_all`テストはreceiver別キューにテストデータを直接投入して待機処理を確認します。実際のSerial receiverプロセスやシリアルポートを起動するものではありません。
- 設定ファイル、シナリオ、ログ出力の一時データは`TemporaryDirectory`またはpytestの`tmp_path`内に作成し、テスト後に削除します。
- プロファイル検証テスト（`test_profiles.py`）と、Serial子プロセス用設定のロードテスト（`test_config_loading.py`）は、`configs/basic-serial.json`などを読み込みます。テスト側でリポジトリのパスを解決するため、呼び出し時のカレントディレクトリには依存しません。ただし`test_config_utils.py`のパス解決テストは、`monkeypatch`でカレントディレクトリを切り替えて検証します。
- ミリ秒→秒変換のテストは、ソケット・プロセス・シリアルAPIを`Mock`に差し替え、各境界へ渡される値を確認します。実際の接続やプロセス起動は行いません。
- 自動テストではSerial sender / receiverのプロセス起動やシリアル通信を実行しません。実機を使わないSerialのプロセス間通信確認は、次の手動スモークテストで行えます。

## 5. 実機を使わないSerialスモークテスト

`tests/command.sh`は、Linux上で`socat`を使って2組の仮想シリアルポートを作成します。`configs/basic-serial.json`のポート指定に対応しています。

| 仮想ポートペア | 設定上の用途 |
| :--- | :--- |
| `/tmp/ttyV0` ↔ `/tmp/ttyV1` | `target1_sender` ↔ `target1_receiver` |
| `/tmp/ttyV2` ↔ `/tmp/ttyV3` | `target2_sender` ↔ `target2_receiver` |

1. Linux環境で`socat`をインストールし、利用可能であることを確認します。
2. 端末1でリポジトリルートから次を実行し、プロセスを起動したままにします。

   ```bash
   bash tests/command.sh
   ```

3. 端末2で同じリポジトリルートから基本シナリオを実行します。

   ```bash
   uv run com-test-controller --profile basic-serial --scenario basic-communication.json
   ```

4. 実行ログの`RUN SUMMARY`が`status=success`であることを確認します。終了後、端末1で`Ctrl+C`を押して仮想ポートを停止します。

この確認では、Serial sender / receiverプロセスの起動、仮想ポート経由の送受信、シナリオの受信待ちを実行できます。実デバイスの電気的特性、実ポートのドライバーやボーレート動作、対象機器固有の応答を検証するものではありません。`tests/command.sh`を使った実行は自動テスト（pytest）の件数には含めず、実施した場合は自動テスト結果と区別して記録してください。

## 6. 未検証範囲

自動テストの成功は、実機での通信動作を保証するものではありません。以下は個別の環境で確認が必要です。

- 実シリアルポートの電気的接続、対象機器との送受信タイミング・応答
- 実CANoeのIPアドレス、UDPポート、FDX Descriptionとのgroup ID・payloadサイズの整合
- 実CANoe FDX endpointとのIPv4/IPv6 UDP/TCP相互運用
- 実CANoeでの計測開始・停止、FDX Descriptionに基づくシステム変数更新と読取応答

実機確認では、対象機器・通信方式・プロファイル名を記録し、自動テストおよび仮想シリアルポートでの確認結果と区別してください。