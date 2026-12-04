//+------------------------------------------------------------------+
//| ExportSymbolsM1.mq5 — read-only M1 export for MANY symbols.        |
//| NO trading, NO orders, NO login. ORDERS=0.                         |
//|                                                                  |
//| Writes one <symbol>_m1_year.csv + <symbol>_m1_year.spec.json per   |
//| symbol into MQL5/Files, so the offline kit can screen them all.    |
//|                                                                  |
//| How to run (once):                                               |
//|   1) MetaEditor (F4) -> open this file -> Compile.                 |
//|   2) MT5 -> Navigator -> Scripts -> ExportSymbolsM1 -> drag on any |
//|      chart. In the inputs dialog set InpSymbols (comma-separated)  |
//|      or leave EMPTY to export every Market Watch symbol.           |
//|   3) It exports each symbol's ~1 year of M1.                       |
//|                                                                  |
//| If a symbol returns little history: open its M1 chart, scroll back |
//| to load deep history (Tools>Options>Charts>Max bars = large), then |
//| run again.                                                        |
//+------------------------------------------------------------------+
#property script_show_inputs
#property strict

input int    InpDays    = 365;                 // days of history per symbol
input string InpSymbols = "";                  // comma-separated; EMPTY = all Market Watch symbols
input string InpSuffix  = "_m1_year.csv";      // output file suffix (MQL5/Files)

string Sanitize(string s)
{
   string out = s;
   StringReplace(out, "/", "_");
   StringReplace(out, "\\", "_");
   StringReplace(out, " ", "_");
   StringReplace(out, "#", "_");
   StringReplace(out, ".", "_");
   return out;
}

bool ExportOne(string sym, long off, datetime from, datetime to)
{
   if(!SymbolSelect(sym, true))
   {
      Print("  skip ", sym, " (SymbolSelect failed)");
      return false;
   }
   MqlRates rates[];
   int copied = CopyRates(sym, PERIOD_M1, from, to, rates);
   if(copied <= 0)
   {
      Print("  skip ", sym, " (CopyRates=", GetLastError(), "; open its M1 chart & scroll back)");
      return false;
   }
   double point = SymbolInfoDouble(sym, SYMBOL_POINT);
   if(point <= 0) point = 0.01;
   int digits = (int)SymbolInfoInteger(sym, SYMBOL_DIGITS);

   string fname = Sanitize(sym) + InpSuffix;
   int f = FileOpen(fname, FILE_WRITE | FILE_CSV | FILE_ANSI, ',');
   if(f == INVALID_HANDLE) { Print("  FileOpen failed ", sym, ": ", GetLastError()); return false; }
   FileWrite(f, "time_utc", "open", "high", "low", "close", "tick_volume", "spread_points");
   for(int i = 0; i < copied; i++)
   {
      datetime utc = (datetime)((long)rates[i].time - off);
      MqlDateTime dt; TimeToStruct(utc, dt);
      string ts = StringFormat("%04d-%02d-%02d %02d:%02d:%02d",
                               dt.year, dt.mon, dt.day, dt.hour, dt.min, dt.sec);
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

   string specName = fname; StringReplace(specName, ".csv", ".spec.json");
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
   Print("  exported ", sym, ": ", copied, " M1 bars -> ", fname);
   return true;
}

void OnStart()
{
   datetime to   = TimeCurrent();
   long span     = (long)InpDays * 86400;
   datetime from = (datetime)((long)to - span);
   long off      = (long)(TimeCurrent() - TimeGMT());

   string syms[];
   int n = 0;
   if(StringLen(InpSymbols) > 0)
   {
      string parts[];
      int cnt = StringSplit(InpSymbols, ',', parts);
      n = cnt;
      ArrayResize(syms, cnt);
      for(int i = 0; i < cnt; i++)
      {
         string s = parts[i];
         StringTrimLeft(s); StringTrimRight(s);
         syms[i] = s;
      }
   }
   else
   {
      int total = SymbolsTotal(true); // Market Watch only
      n = total;
      ArrayResize(syms, total);
      for(int i = 0; i < total; i++) syms[i] = SymbolName(i, true);
   }

   Print("Exporting ", n, " symbols, ", InpDays, " days each ...");
   int ok = 0;
   for(int i = 0; i < n; i++)
   {
      if(StringLen(syms[i]) == 0) continue;
      if(ExportOne(syms[i], off, from, to)) ok++;
   }
   string dataPath = TerminalInfoString(TERMINAL_DATA_PATH);
   Print("DONE: ", ok, "/", n, " symbols exported to ", dataPath, "\\MQL5\\Files\\");
   Print("Copy that whole Files folder (or the *_m1_year.csv + .spec.json) to the Linux box,");
   Print("then run the offline report with --screen-dir pointing at it.");
}
//+------------------------------------------------------------------+
