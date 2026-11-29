# コマンド一覧

すべてのコマンドで `--ip`, `--access-code`, `--serial`, `--timeout` のグローバル上書きが可能です。

## `config`

接続情報や Bambu Studio のデフォルトパスを保存・表示します（表示時は Access Code をマスク）。

```powershell
bambu-cli config --ip 192.168.1.50 --access-code 12345678 --serial 01P00A000000000
bambu-cli config --bambu-studio "C:\path\to\bambu-studio.exe"
```

## `status`

MQTT からリアルタイムのテレメトリ（`state`, `file`, `progress_pct`, `remaining_min`, `layer`, `nozzle_temp_c`, `bed_temp_c`, `chamber_temp_c`, `light`, `wifi`）を取得します。

```powershell
bambu-cli status
bambu-cli status --json
```

## `ams`

A1 miniの最新ステータスをLAN経由で取得します。AMS Liteの各スロットについて、装着の有無、材質、ラベル、登録済みの色コードを表示します。外部スプールは対象外です。

```text
bambu-cli ams [--studio] [--json] [--ca-file PATH]
```

`--studio` なしでは設定済みのプリンター接続を使います。`--studio` を付けると、現在の Windows 版 Bambu Studio の LAN 接続と、選択中の A1 mini に保存された認証情報を使います：

```powershell
bambu-cli ams --json
bambu-cli ams --studio --json
```

グローバルな接続オプションはサブコマンドの前に置きます。Studio に稼働中の LAN 接続が一意にない場合は、確認済みのプリンターアドレスを `--ip` で指定します：

```powershell
bambu-cli --ip 192.168.1.50 ams --studio --json
```

CA 証明書は既定で Bambu Studio のインストール先から取得します。別の CA ファイルを使う場合は `--ca-file PATH` を指定してください。

## `slice`

Bambu Studio CLI をヘッドレス実行して `.gcode.3mf` を生成します。

```powershell
bambu-cli slice .\model.stl --output-dir .\out --settings "machine.json;process.json" --filaments "filament.json"
```

## `upload`

スライス済み `.gcode.3mf` を LAN FTPS（ポート `990`）でプリンターへ転送します。

```powershell
bambu-cli upload .\model.gcode.3mf
```

## `print`

必要に応じてスライスを行い、FTPS 転送した上で MQTT（ポート `8883`）から印刷を開始します。

```powershell
bambu-cli print .\model.gcode.3mf
bambu-cli print .\model.gcode.3mf --no-ams
bambu-cli print .\model.stl --slice --settings "machine.json;process.json" --filaments "filament.json"
```

## `pause` / `resume` / `stop` / `light` / `gcode`

```powershell
bambu-cli pause
bambu-cli resume
bambu-cli stop
bambu-cli light on
bambu-cli light off
bambu-cli gcode "G28"
```
