# PCM WAVEの区間と読み取り境界
<!-- authority: agent -->

RIFF/WAVEで、可変長の読み取りを画像以外に適用する。RIFFは外側に総長、内側に各チャンクの長さと奇数長のパディングを持つ。PNGのCRCが性能を支配したため、ここでは音声サンプルを解釈せずに捨て、区間処理の構造と費用を直接測る。 [RIFFの配置](https://learn.microsoft.com/en-us/windows/win32/xaudio2/resource-interchange-file-format--riff-)・[PCMのフィールド](https://tech.ebu.ch/docs/tech/tech3285.pdf)

対象はリトルエンディアンのRIFF/WAVEで、整数PCM、1個の `fmt ` に続く1個の `data`。チャンネル、レート、8・16・24・32ビット、ブロック幅、バイトレートを照合する。トップレベルの他のチャンクは読み捨てる。RIFF内のチャンク範囲、必要なゼロのパディング、宣言した終端とEOFの一致を検査する。1 GiBまで。RF64、RIFX、WAVE_FORMAT_EXTENSIBLE、圧縮音声、LIST内部の解釈は対象外。

標準入力では指定した全バイトが届いたことを確認する。通常ファイルでメタデータだけが必要な場合は、seekが使える既存実装に利点があるため、ストリーム走査の比較と区別する。音声の検査条件を保ったまま位置の保持と端数処理を減らせるか、バイト畳み込みと論理幅の指定を同じ規則で比較する。小さい実サンプルはCPythonの固定版、拡大試験は同じサンプルのPCMを繰り返して正しい長さにしたものを使う。 [音声試験データ](https://github.com/python/cpython/tree/ebf955df7a89ed0c7968f79faec1de49f61ed7cb/Lib/test/audiodata)
