//+------------------------------------------------------------------+
//| ExportGoldM1.mq5 — read-only export of ~1 year of M1 to CSV.       |
//| NO trading, NO orders, NO login. ORDERS=0.                         |
//|                                                                  |
//| How to run (once):                                               |
//|   1) Open this file in MetaEditor (F4 in MT5), press Compile.    |
//|   2) In MT5 open a XAUUSD (gold) M1 chart.                       |
//|   3) Navigator -> Scripts -> ExportGoldM1 -> drag onto chart.    |
//|   4) It writes xauusd_m1_year.csv + .spec.json into MQL5/Files.  |
//|   5) MT5: File -> Open Data Folder -> MQL5 -> Files. Copy that   |
//|      file path, then re-run the bash command with                |
//|      --mt5-csv /path/to/xauusd_m1_year.csv                       |
//|                                                                  |
//| If CopyRates returns little history: scroll the M1 chart back    |
//| (or Tools>Options>Charts>Max bars in chart = large), then run    |
//| again so the terminal downloads the deep history first.          |
//+------------------------------------------------------------------+
#property script_show_inputs

// Broker server clock minus UTC in hours (this Alpari account: +2 in winter).
// Used unless InpServerOffsetAuto=true. Set it from MT5's own Market Watch
// clock, not from the terminal: with the wrong offset the replay learns the
// wrong hours as "bad" and the live trader refuses valid signals.
input double InpServerOffsetHours = 2.0;
input bool   InpServerOffsetAuto  = false;
#property strict

input int    InpDays     = 365;                  // days of history to export
input string InpFileName = "xauusd_m1_year.csv"; // output file name (MQL5/Files)

void OnStart()
{
   string sym = _Symbol;
   datetime to   = TimeCurrent();
   long span     = (long)InpDays * 86400;
   datetime from = (datetime)((long)to - span);

   MqlRates rates[];
   int copied = CopyRates(sym, PERIOD_M1, from, to, rates);
   if(copied <= 0)
   {
      Print("CopyRates failed (", GetLastError(), "). Open the ", sym,
            " M1 chart, scroll back to load history, then run again.");
      return;
   }

   // server-time -> UTC offset.
   //
   // NEVER (TimeCurrent() - TimeGMT()): TimeGMT() inside the terminal is derived
   // from the terminal's own clock, and under Wine that clock is misconfigured.
   // With such a clock the "UTC" export is not UTC at all; the offline replay
   // then learns bad hours for shifted session buckets, and the live trader
   // faithfully refuses mothers at the correct hour. That is exactly how the
   // layout of 2026-12-11 (bad London includes +7, the hour of a valid signal)
   // came to be. InpServerOffsetHours defaults to the broker's real +2.
   long off = 0;
   if(InpServerOffsetAuto) off = (long)(TimeCurrent() - TimeGMT());
   else                    off = (long)((double)InpServerOffsetHours * 3600.0);
   Print("server_time -> UTC offset: ", (int)off, "s (",
         (InpServerOffsetAuto ? "AUTO from TimeGMT - can be wrong" : "FIXED input"),
         "). Broker server minus UTC.");
   double point = SymbolInfoDouble(sym, SYMBOL_POINT);
   if(point <= 0) point = 0.01;
   int digits = (int)SymbolInfoInteger(sym, SYMBOL_DIGITS);

   int f = FileOpen(InpFileName, FILE_WRITE | FILE_CSV | FILE_ANSI, ',');
   if(f == INVALID_HANDLE) { Print("FileOpen failed: ", GetLastError()); return; }
   FileWrite(f, "time_utc", "open", "high", "low", "close", "tick_volume", "spread_points");

   for(int i = 0; i < copied; i++)
   {
      datetime utc = (datetime)((long)rates[i].time - off);
      MqlDateTime dt; TimeToStruct(utc, dt);
      string ts = StringFormat("%04d-%02d-%02d %02d:%02d:%02d",
                               dt.year, dt.mon, dt.day, dt.hour, dt.min, dt.sec);
      // normalize spread to the harness unit: 1 spread_point = $0.001
      int sp_norm = (int)MathRound(rates[i].spread * point / 0.001);
      FileWrite(f, ts,
                DoubleToString(rates[i].open,  digits),
                DoubleToString(rates[i].high,  digits),
                DoubleToString(rates[i].low,   digits),
                DoubleToString(rates[i].close, digits),
                IntegerToString((long)rates[i].tick_volume),
                IntegerToString(sp_norm));
   }
   FileClose(f);

   // broker spec sidecar so the test uses YOUR contract size / tick value
   string specName = InpFileName;
   StringReplace(specName, ".csv", ".spec.json");
   int g = FileOpen(specName, FILE_WRITE | FILE_ANSI);
   if(g != INVALID_HANDLE)
   {
      string js = "{\n";
      js += StringFormat("  \"symbol\": \"%s\",\n", sym);
      js += StringFormat("  \"point\": %.5f,\n", point);
      js += StringFormat("  \"digits\": %d,\n", digits);
      js += StringFormat("  \"currency_profit\": \"%s\",\n", SymbolInfoString(sym, SYMBOL_CURRENCY_PROFIT));
      js += StringFormat("  \"trade_contract_size\": %.2f,\n", SymbolInfoDouble(sym, SYMBOL_TRADE_CONTRACT_SIZE));
      js += StringFormat("  \"trade_tick_size\": %.5f,\n", SymbolInfoDouble(sym, SYMBOL_TRADE_TICK_SIZE));
      js += StringFormat("  \"trade_tick_value\": %.5f,\n", SymbolInfoDouble(sym, SYMBOL_TRADE_TICK_VALUE));
      js += StringFormat("  \"trade_calc_mode\": %d,\n", (int)SymbolInfoInteger(sym, SYMBOL_TRADE_CALC_MODE));
      js += StringFormat("  \"volume_min\": %.2f,\n", SymbolInfoDouble(sym, SYMBOL_VOLUME_MIN));
      js += StringFormat("  \"volume_max\": %.2f,\n", SymbolInfoDouble(sym, SYMBOL_VOLUME_MAX));
      js += StringFormat("  \"volume_step\": %.2f\n", SymbolInfoDouble(sym, SYMBOL_VOLUME_STEP));
      js += "}\n";
      FileWriteString(g, js);
      FileClose(g);
   }

   string dataPath = TerminalInfoString(TERMINAL_DATA_PATH);
   Print("Exported ", copied, " M1 bars of ", sym, " to: ",
         dataPath, "\\MQL5\\Files\\", InpFileName);
   Print("Now re-run the bash command with --mt5-csv pointing to that file.");
}
//+------------------------------------------------------------------+
