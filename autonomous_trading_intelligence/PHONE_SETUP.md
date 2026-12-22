# Phone-first setup (iPhone + Google Colab)

1. Download the latest project ZIP from this conversation into the iPhone Files app.
2. Download `ATI_Phone_First_Research_and_Forward_Testing.ipynb`.
3. Open Safari and visit https://colab.research.google.com/. Sign in to Google if prompted.
4. In Colab, use File → Upload notebook and choose the downloaded `.ipynb` file from Files.
5. Run the notebook from top to bottom. When prompted, upload the project ZIP from Files.
6. The notebook runs tests, checks live Binance public API access from the cloud runtime, downloads historical candles, runs backtests and walk-forward validation, and starts a bounded 20-cycle paper session.
7. Download the generated reports and SQLite paper ledger when prompted.

## Limitations

- Google Colab sessions are temporary and can disconnect; this is not 24/7 forward testing.
- The iPhone can control the notebook, but computation runs on Colab's temporary cloud runtime.
- The included notebook uses Binance public spot data by default; the CLI also supports a read-only Bybit public spot adapter. Neither provides gold, index, options GEX, institutional order flow or full depth heatmap data.
- Paper execution is simulated. No real orders or withdrawals occur.
- Never upload exchange secrets or wallet private keys to this notebook. It does not need them.
