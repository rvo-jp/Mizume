# 同じSPGのCRC計算を既存のネイティブ実装に替える
<!-- authority: agent -->

[PNGの実験](PNG_CHUNK_AUDIT.md) では、同じチェックサム計算で可変長読み取りに替えても時間はほぼ変わらなかった。Mizumeだけで計算を8バイト単位にするとCPU時間は約4.3〜4.4倍改善し、最適化済みのRustライブラリに対して約2.6〜3.1倍残った。次はパーサ、入出力、検査条件を固定し、借りた範囲のCRCだけを成熟した処理に替えた場合の上限を測る。

## 対照

比較元は固定コミット `bda2ea70` のPNGコンポーネント。処理系で発行した純SPG版と、その発行時のLLVM IRで借用範囲を畳み込む関数一つを置き換えて再リンクした版を使う。発行時の構造と保存条件は同じ。置き換え後の実行ファイルは、試験側が終了値、診断、観測結果を独立に確認する。この研究用の再リンクを、処理系の自動選択やSPGの外部呼び出し機能として提供していない。

zlibの `crc32_z` は32ビットの標準CRCを計算し、公開境界で前処理と後処理の補数を適用する。Mizumeの更新は補数変換前の状態を受け渡すので、接続部が渡す前と受け取った後に変換する。空の範囲では元の状態を返す。ライブラリには読み取り専用の連続範囲とその長さを渡す。 [zlibのチェックサム関数](https://zlib.net/manual.html#Checksum)

型検査済みの借用、保存した検査例、既存のネイティブ処理を組み合わせる構成の実行費用を測る。実用の選択肢には、処理系で元の漸化式との等価性を確認して加速する方式、承認した標準モジュールと固定したネイティブ実装を結ぶ方式、可搬なSPG実装の継続利用がある。GCCにも、特定のCRCループを命令や表へ替える既存の最適化がある。一般化の判断では、他の処理で同じ選択境界が必要か、可搬な実装に戻れるか、対象外の式を誤って認識しないかを確認する。 [GCCのCRC最適化](https://gcc.gnu.org/onlinedocs/gcc-15.2.0/gcc/Optimize-Options.html#index-foptimize-crc)

## 再現

zlibの開発ヘッダーとClangがある環境で、研究ブランチの処理系と `benchmarks/files/projection_rust/Cargo.toml` の `png-chunks-rust` をリリースビルドする。画像の取得元とSHA-256は [PNGの測定](../measurements/png-chunks/results.json) にある。

```sh
python3 -m benchmarks.files.png_crc_provider \
  --binary "$mizume" --rust "$png_rust" \
  --input "$webb" 3863cca00b6c080f00a697f98780ceb95a691acea281f3afe31c8df26e723aa5 \
  --input "$exoplanet" 1c905a311a3885229917179cec4f406aad60940a63046981250b6516024b5c43 \
  --rounds 15
```

`--check-only` では実行時間を測らず、zlibに接続する試験、CLIの対照、入力のハッシュと出力の照合を行う。

## 結果

| macOS arm64、CPU中央値 | Webb 29.2 MB | Exoplanet Scale 18.3 MB |
| --- | ---: | ---: |
| Mizumeの純粋な1バイト更新 | 160.36 ms | 101.60 ms |
| 同じSPGのCRCをzlibに接続 | 8.03 ms | 6.13 ms |
| Rust、crc32fast 1.5.0 | 12.02 ms | 9.15 ms |
| Rust、同じzlib | 7.84 ms | 6.55 ms |

実行順を交替して、入力ごとに15回測った。同じzlibを利用するとMizumeとRustの差は小さく、CRC計算の選択が元の約17〜20倍の差を説明した。処理系を介した高速な計算の再利用が成立するかを評価した結果であり、開発の総コストはこの比較から得られない。

zlibへの接続部では、26種の初期値、全256種の1バイト入力、空、非整列、長さの端数、途中状態からの継続を含む計37,076件を、ビット単位で更新する独立実装と照合した。macOSのzlib 1.2.12とDebianの1.3.1で一致した。2枚の実画像と、23条件の名前付きファイル・標準入力で、CLIの診断と結果も一致した。 [測定と検証](../measurements/png-chunks/provider/results.json)・[個々の試行](../measurements/png-chunks/provider/trials.jsonl)

既存のKernelの等価性検査で、純粋な1ビット計算を8回適用する実装と、CRC表で1バイトを更新する実装が、任意の32ビット状態と任意の入力値の下位8ビットに対して一致することも証明した。CastagnoliのCRC表と、最終要素だけを1ビット変えた表は反例を返して拒否した。証明の対象はSPGの計算。zlib側のC実装にはAPIの契約と上記の観測を適用する。

```sh
MIZUME_Z3="$z3" python3 -m benchmarks.files.png_crc_proof --binary "$mizume"
```

### 組み立てた実際の更新を確認してから選ぶ

`--prove` を指定すると、研究用の実行器は発行済みSPGから対象の `fold_view` を取得する。現在の状態とオクテットをこの順に直接渡す2引数の純粋な関数が対象。実際の式を一時グラフへ移し、ビット単位の独立した参照実装との等価性を、通常のKernelの保存条件で照合する。照合したSPGとLLVM IRのハッシュ、LLVM関数と対象SPGノードIDの対応を確認してから再リンクする。

表の最後の1ビットだけを変えた場合と、多項式をCastagnoliに変えた場合は、別々に反例を検出した。引数を逆順にした場合は構造の条件で拒否した。ソルバーを利用できない環境では、純粋なMizumeの成果物で同じ出力を確認した。

macOSで実際の更新を証明するKernel呼び出しは約0.18秒で、準備を含む選択が0.30秒、研究用の再リンクが0.36秒だった。Debian arm64でもZ3 4.13.3で同じ選択と拒否を確認し、ソルバーなしで純粋なバイナリに戻った。通常の発行へ組み込む判断では、同じ定義と対象が続く場合に証明を再利用できるか、対象環境にある実装の識別情報を成果物に結び付けられるか、ソルバー・ライブラリを使えない場合に可搬な実装で発行できるかを確認する。 [選択・拒否・フォールバックの記録](../measurements/png-chunks/provider/selection.json)

再現コマンドに `--check-only --prove` を加え、 `MIZUME_Z3` にZ3を指定すると、速度の測定の代わりにこの選択と検証を行う。

### 承認した静的アーカイブの識別

`--archive "$libz_a" --archive-sha256 "$approved_sha256"` を加えると、実行照合と再リンクに同じ自己完結型の静的アーカイブを使う。macOS arm64とDebian arm64でzlib 1.3.1を照合した。生成物の直接の動的依存は各OSの標準Cライブラリだけだった。記録は対象ごとの静的アーカイブ、組み立てたSPG、LLVM IR、置換した関数、生成物のSHA-256を含む。

Debianでは同じ名前のSHA-256不一致と、正しいSHA-256を渡した薄いアーカイブの両方を拒否した。入力したCRC状態をそのまま返す誤実装は、アーカイブのSHA-256が合っていても実行照合で拒否された。ソルバーが利用できない場合は純SPG版で画像を照合した。 [アーカイブごとの照合、拒否、フォールバック](../measurements/png-chunks/provider/pinned-archives.json)

### 発行時に組み込んだ実装を検査する

`--publish-provider` を加えると、研究用のClangラッパーを一回の発行のために使う。元のLLVM IR、対象の畳み込み、リンク引数、ファイル処理のランタイム、C接続部と静的アーカイブを照合し、リンクする一関数だけを差し替える。処理系は候補の実行ファイルで通常の保存条件を検証し、合格時に発行する。実行ファイルのSHA-256を発行レシートと照合し、組み立て済みSPGは純SPG版と同じバイト列だった。

macOS arm64とDebian arm64で各15件の保存例を通過した。実画像2件と23条件を名前付きファイルと標準入力で確認した。正しいハッシュで承認した誤実装は、リンク後に7件の保存例から拒否された。IRまたはアーカイブのハッシュの不一致はリンク前に拒否された。いずれの拒否でもグラフと先の成果物を保持し、新しい出力を作らなかった。 [実行した条件と成果物の識別](../measurements/png-chunks/provider/verified-delivery.json)

開発版の通常の畳み込みは引き続き純粋な更新に限る。実験ではホストのClangとライブラリを信頼する。今後、通常の発行へ組み込む場合は、既存の静的アーカイブの発行経路でシンボルの所有元を一度だけ確定し、複数のC依存がある場合も承認した実装が使われることを検査する。別の実用途で同じ境界が必要になるまでは、プロバイダーを登録する言語機能を増やす根拠はない。

### 上流の同じソースから通常のC依存を再構築する

zlib 1.3.1の同じコミットとこの研究のC接続部から、別名の二つのディレクトリで `libprovider.a` をビルドした。macOS arm64、Debian arm64のそれぞれで二つの出力が一致した。既存の `native_archive` にハッシュを指定し、`const_u8_bytes` を使う通常の `c_import` でこの接続部を呼ぶ共有ライブラリを発行できた。各環境で5件の保存例とC ABIを経由した6件の独立照合が通った。接続部を指定するアーカイブの欠落と改変を拒否し、同じ `unsafe_c_call` を畳み込みの更新に使う編集も `invalid_fold_update` で拒否した。 [固定した上流版](https://github.com/madler/zlib/releases/tag/v1.3.1)・[再構築と既存の発行経路](../measurements/png-chunks/provider/rebuilt-archive.json)

再構築は空のビルドディレクトリに固定コミットを展開して行う。アーカイブはホストごとに識別する。

```sh
git -C "$zlib" archive 51b7f2abdade71cd9bb0e7a373ef2610ec6f9daf | tar -xf - -C "$build"
(
  cd "$build"
  export LC_ALL=C ZERO_AR_DATE=1
  CC=clang CFLAGS="-O3 -fPIC" ./configure --static
  make -j1 libz.a
  clang -I. -O3 -fPIC -c "$adapter" -o adapter.o
  cp libz.a libprovider.a
  ar rcs libprovider.a adapter.o
)
```

`adapter` はこの研究の [接続部](../../benchmarks/files/png_crc_provider.c) の絶対パス。既存のCインポートでは `mizume_probe_crc32` に `{"params":["const_u8_bytes","u32"],"returns":"u32"}` を指定する。借用範囲を参照するだけの高速化を畳み込み内で使う場合は、ホスト承認と純粋なSPG更新の証明を結び付ける別の境界が必要になる。 [既存の版固定と配置](../PROTOCOL.md#外部アーカイブの版を固定する)

### 同じ純粋な更新の証明を引き継ぐ

組み立て済みPNGから取得したCRC更新を一時SPGへ移し、`record-proofs` で一度承認した。別ディレクトリと別プロセスで毎回SPGを作り直し、承認済み記録の指定なしと指定ありを交替して各7回実行した。全試行で同値性が成立し、Z3起動は毎回1回から0回になった。検証付きの編集にかかった実時間の中央値は約0.182秒から0.105秒になった。表の最後の1ビットを変えると記録を再利用せず、Z3を1回起動して不一致を検出した。

測定では起動数を数えるラッパーを `MIZUME_Z3` に指定した。省けたのは同じスカラー計算の再証明。型検査、ネイティブライブラリの版照合、成果物の発行検査はそれぞれ行う。 [既存の承認済み証明](../PROTOCOL.md#承認したソルバーの結果を別のプロセスに引き継ぐ)・[試行と反例](../measurements/png-chunks/provider/proof-reuse.json)
