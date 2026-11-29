# テスト仕様書

## 1. 目的と実行環境

この文書は、`tests/`にある自動テストの対象範囲、実行方法、未検証範囲を説明します。テストにはPython標準ライブラリの`unittest`を使用し、テスト専用の追加依存はありません。

- Python 3.11以上
- `uv run`でプロジェクト依存関係を含む環境を使用

## 2. 実行方法

全テストを実行します。

```bash
uv run python -m unittest discover -s tests -v
```

特定ファイルだけ実行する場合は、`-p`でテストファイルを選択します。
リポジトリルート以外から実行するときは、`--project`と`-s`にリポジトリの絶対パスを指定します。

```bash
uv run python -m unittest discover -s tests -p test_fdx.py -v
uv run python -m unittest discover -s tests -p test_fdx_description.py -v
uv run python -m unittest discover -s tests -p test_profiles.py -v
uv run python -m unittest discover -s tests -p test_wait_for_all.py -v
```

```bash
uv run --project /path/to/com-test-controller python -m unittest discover \
  -s /path/to/com-test-controller/tests -p 'test_fdx*.py' -v
```

構文チェックも行う場合:

```bash
uv run python -m compileall -q src tests
```

成功時、unittestの最後に実行件数と`OK`が表示されます。テスト件数は追加・変更に応じて変わります。

## 3. テスト一覧

| ファイル | テスト数 | 検証内容 |
| :--- | ---: | :--- |
| `tests/test_common.py` | 1 | console / fileログの日時が`秒.ミリ秒`形式で一度だけ出力されること |
| `tests/test_fdx.py` | 15 | FDX 2.1ヘッダー、複数コマンド、byte order、UDP/TCP framing、IPv4/IPv6 datagram上限とIPv6 loopback、DataExchange / DataRequest、FreeRunning・Status・FunctionCall command、応答解析とエラー処理 |
| `tests/test_fdx_description.py` | 8 | テスト専用FDX Description XMLを使ったgroup・field情報取得、数値field・bytearrayのencode/decode、endianness、値域・サイズ・XML検証、ファイル未存在時のエラー |
| `tests/test_fdx_controller.py` | 3 | テスト専用設定の相対XMLパス解決とシナリオ検証、およびControllerシナリオからFDX計測制御、複数コマンドdatagram、FreeRunning受信、StatusRequest、FunctionCall応答、名前付きfield送受信までをローカルUDPモックで統合検証。TCP用データ上限も検証 |
| `tests/test_profiles.py` | 5 | プロファイルとシナリオのパス解決、既存の明示パス指定、プロファイル外パスの拒否、`basic-serial`設定・シナリオ検証、`send_file.file`のシナリオ基準解決 |
| `tests/test_serial_line_endings.py` | 7 | Serial senderの送信改行、ファイル送信改行、receiverの分割、設定値の検証と既定値 |
| `tests/test_timeout_units.py` | 8 | `ControlConfig`がcontrollerタイムアウトをミリ秒単位で保持し、ソケット・送信・起動待ち・子プロセス終了の各境界で秒へ変換すること、sender / receiver設定のミリ秒変換、sender単体設定パスの必須化 |
| `tests/test_wait_for_all.py` | 4 | 複数Serial receiverの条件を1つの共通期限で待ち、待機前にキューへ到着済みのデータを照合すること、未一致時のタイムアウト、receiver重複拒否と後続stepの検証 |

## 4. テストの分離と副作用

- FDX統合テストは`127.0.0.1`の一時UDPポートを使い、CANoeや実ネットワークを必要としません。
- IPv6 loopbackテストは`::1`を使用し、環境でIPv6 loopbackが利用できない場合はskipします。FDX Descriptionの自動テストは`tests/fixtures/`内の独自テストデータを使い、外部サンプルの配置や実機FDX通信を必要としません。
- `wait_for_all`テストはreceiver別キューにテストデータを直接投入して待機処理を確認します。実際のSerial receiverプロセスやシリアルポートを起動するものではありません。
- 設定ファイル、シナリオ、ログ出力の一時データは`TemporaryDirectory`内に作成し、テスト後に削除します。
- プロファイル検証テストは、`configs/basic-serial.json`と`scenarios/basic-communication.json`を読み込みます。テスト側でリポジトリのパスを解決するため、呼び出し時のカレントディレクトリには依存しません。
- `unittest`ではSerial sender / receiverのプロセス起動やシリアル通信を実行しません。実機を使わないSerialのプロセス間通信確認は、次の手動スモークテストで行えます。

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

この確認では、Serial sender / receiverプロセスの起動、仮想ポート経由の送受信、シナリオの受信待ちを実行できます。実デバイスの電気的特性、実ポートのドライバーやボーレート動作、対象機器固有の応答を検証するものではありません。`tests/command.sh`を使った実行は`unittest`のテスト件数には含めず、実施した場合は自動テスト結果と区別して記録してください。

## 6. 未検証範囲

自動テストの成功は、実機での通信動作を保証するものではありません。以下は個別の環境で確認が必要です。

- 実シリアルポートの電気的接続、対象機器との送受信タイミング・応答
- 実CANoeのIPアドレス、UDPポート、FDX Descriptionとのgroup ID・payloadサイズの整合
- 実CANoe FDX endpointとのIPv4/IPv6 UDP/TCP相互運用
- 実CANoeでの計測開始・停止、FDX Descriptionに基づくシステム変数更新と読取応答

実機確認では、対象機器・通信方式・プロファイル名を記録し、自動テストおよび仮想シリアルポートでの確認結果と区別してください。
