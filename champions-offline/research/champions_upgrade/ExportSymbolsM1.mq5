//+------------------------------------------------------------------+
//| ExportSymbolsM1.mq5 — read-only M1 export for MANY symbols.      |
//| NO trading, NO orders, NO login. ORDERS=0.                       |
//|                                                                  |
//| Corrected audit version:                                         |
//| * Default range starts at 2024.01.01 so calendar-year tests for  |
//|   2025 and 2026 also have the prior year needed for calibration. |
//| * Spread is NOT rounded through the old gold-centric             |
//|   "spread_points * 0.001" unit. The CSV keeps BOTH:              |
//|     spread_points = raw MT5 MqlRates.spread, in broker points;   |
//|     spread_price  = spread_points * SYMBOL_POINT, in price units.|
//| * The .spec.json sidecar keeps full-precision point/tick values  |
//|   plus tick_value_profit/loss, stops/freeze levels and swaps.    |
//|                                                                  |
//| Writes one <symbol><InpSuffix> CSV + matching .spec.json per     |
//| symbol into MQL5/Files.                                          |
//|                                                                  |
//| How to run (once):                                               |
//|   1) Put this file in MQL5/Scripts (download command is in the   |
//|      offline README / chat instructions).                        |
//|   2) MetaEditor (F4) -> open ExportSymbolsM1.mq5 -> Compile.     |
//|   3) MT5 -> Navigator -> Scripts -> ExportSymbolsM1 -> drag on   |
//|      any chart. Leave InpSymbols EMPTY to export every visible   |
//|      Market Watch symbol, or give a comma-separated list.        |
//|   4) Check Experts: it must print the symbol count you expect    |
//|      (for example 21) and finish with DONE ok/total.             |
//|                                                                  |
//| If a symbol returns little history: open its M1 chart, set       |
//| Tools>Options>Charts>Max bars to a large value, scroll back to   |
//| load deep history, then run again.                               |
//|                                                                  |
//| Time note: MqlRates.time is broker server time. The offset is    |
//| FIXED by InpServerOffsetHours (+2 for this Alpari account), not  |
//| read from TimeGMT(): inside the terminal that clock comes from   |
//| the terminal's own local clock, and when it is wrong the "UTC"   |
//| export is shifted -- the replay then learns bad session hours    |
//| that do not exist and the live trader refuses valid signals.     |
//+------------------------------------------------------------------+
#property script_show_inputs
#property strict
#property version   "2026.12.12"
#property description "M1 export, read-only (no orders). 8 inputs: InpFrom, InpTo, InpDays, InpSymbols, InpSuffix, InpServerOffsetHours, InpServerOffsetAuto, InpPrintInputs"
// THE INPUTS ARE ORDERED BY WHAT THE OPERATOR ACTUALLY SETS. 2026-12-12: the
// dialog on their machine showed FIVE rows (start, end, days, symbols, suffix)
// while the source here had seven, because MT5 keeps the .ex5 that was
// compiled from an older source: InpServerOffsetHours/Auto were introduced in
// 66741ba, so a five-row dialog IS the old build, and the fixed +2h offset that
// keeps the export's clock honest was silently missing. The two offset inputs
// are now the last user inputs, and InpPrintInputs=true prints every input the
// running .ex5 has, so "which build am I running?" is answered in Experts
// instead of guessed from the number of rows.

input datetime InpFrom    = D'2024.01.01 00:00'; // range start (server time); 0 = use InpDays
input datetime InpTo      = 0;                   // range end (server time); 0 = now
input int      InpDays    = 1096;                // fallback days when InpFrom=0
input string   InpSymbols = "";                  // comma-separated; EMPTY = all Market Watch symbols
input string   InpSuffix  = "_m1_2024_2026.csv"; // output suffix in MQL5/Files
input double   InpServerOffsetHours = 2.0;        // broker server minus UTC (hours); this account: +2
input bool     InpServerOffsetAuto  = false;      // true = use TimeGMT (can be wrong under Wine)
input bool     InpPrintInputs       = true;       // print every input of THIS compiled build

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

string JsonEscape(string s)
{
   string out = s;
   StringReplace(out, "\\", "\\\\");
   StringReplace(out, "\"", "\\\"");
   return out;
}

bool WriteSpec(string sym, string fname, double point, int digits, long server_offset_seconds)
{
   string specName = fname;
   StringReplace(specName, ".csv", ".spec.json");
   int g = FileOpen(specName, FILE_WRITE | FILE_ANSI);
   if(g == INVALID_HANDLE) return false;

   double tick_value_profit = SymbolInfoDouble(sym, SYMBOL_TRADE_TICK_VALUE_PROFIT);
   double tick_value_loss   = SymbolInfoDouble(sym, SYMBOL_TRADE_TICK_VALUE_LOSS);
   long spread_now_points   = SymbolInfoInteger(sym, SYMBOL_SPREAD);
   double bid = SymbolInfoDouble(sym, SYMBOL_BID);
   double ask = SymbolInfoDouble(sym, SYMBOL_ASK);

   string js = "{\n";
   js += StringFormat("  \"symbol\": \"%s\",\n", JsonEscape(sym));
   js += StringFormat("  \"point\": %.10f,\n", point);
   js += StringFormat("  \"digits\": %d,\n", digits);
   js += StringFormat("  \"currency_base\": \"%s\",\n", JsonEscape(SymbolInfoString(sym, SYMBOL_CURRENCY_BASE)));
   js += StringFormat("  \"currency_profit\": \"%s\",\n", JsonEscape(SymbolInfoString(sym, SYMBOL_CURRENCY_PROFIT)));
   js += StringFormat("  \"currency_margin\": \"%s\",\n", JsonEscape(SymbolInfoString(sym, SYMBOL_CURRENCY_MARGIN)));
   js += StringFormat("  \"trade_contract_size\": %.10f,\n", SymbolInfoDouble(sym, SYMBOL_TRADE_CONTRACT_SIZE));
   js += StringFormat("  \"trade_tick_size\": %.10f,\n", SymbolInfoDouble(sym, SYMBOL_TRADE_TICK_SIZE));
   js += StringFormat("  \"trade_tick_value\": %.10f,\n", SymbolInfoDouble(sym, SYMBOL_TRADE_TICK_VALUE));
   js += StringFormat("  \"trade_tick_value_profit\": %.10f,\n", tick_value_profit);
   js += StringFormat("  \"trade_tick_value_loss\": %.10f,\n", tick_value_loss);
   js += StringFormat("  \"trade_calc_mode\": %d,\n", (int)SymbolInfoInteger(sym, SYMBOL_TRADE_CALC_MODE));
   js += StringFormat("  \"volume_min\": %.10f,\n", SymbolInfoDouble(sym, SYMBOL_VOLUME_MIN));
   js += StringFormat("  \"volume_max\": %.10f,\n", SymbolInfoDouble(sym, SYMBOL_VOLUME_MAX));
   js += StringFormat("  \"volume_step\": %.10f,\n", SymbolInfoDouble(sym, SYMBOL_VOLUME_STEP));
   js += StringFormat("  \"trade_stops_level_points\": %d,\n", (int)SymbolInfoInteger(sym, SYMBOL_TRADE_STOPS_LEVEL));
   js += StringFormat("  \"trade_freeze_level_points\": %d,\n", (int)SymbolInfoInteger(sym, SYMBOL_TRADE_FREEZE_LEVEL));
   js += StringFormat("  \"spread_points_current\": %d,\n", (int)spread_now_points);
   js += StringFormat("  \"spread_price_current\": %.10f,\n", (double)spread_now_points * point);
   js += StringFormat("  \"spread_float\": %s,\n", (SymbolInfoInteger(sym, SYMBOL_SPREAD_FLOAT) != 0 ? "true" : "false"));
   js += StringFormat("  \"swap_long\": %.10f,\n", SymbolInfoDouble(sym, SYMBOL_SWAP_LONG));
   js += StringFormat("  \"swap_short\": %.10f,\n", SymbolInfoDouble(sym, SYMBOL_SWAP_SHORT));
   js += StringFormat("  \"bid_at_export\": %.10f,\n", bid);
   js += StringFormat("  \"ask_at_export\": %.10f,\n", ask);
   js += StringFormat("  \"server_utc_offset_seconds_at_export\": %d\n", (int)server_offset_seconds);
   js += "}\n";
   FileWriteString(g, js);
   FileClose(g);
   return true;
}

bool ExportOne(string sym, datetime from, datetime to, long server_offset_seconds)
{
   if(!SymbolSelect(sym, true))
   {
      Print("  skip ", sym, " (SymbolSelect failed)");
      return false;
   }

   double point = SymbolInfoDouble(sym, SYMBOL_POINT);
   if(point <= 0) point = 0.01;
   int digits = (int)SymbolInfoInteger(sym, SYMBOL_DIGITS);

   string fname = Sanitize(sym) + InpSuffix;
   int f = FileOpen(fname, FILE_WRITE | FILE_CSV | FILE_ANSI, ',');
   if(f == INVALID_HANDLE) { Print("  FileOpen failed ", sym, ": ", GetLastError()); return false; }
   FileWrite(f, "time_utc", "open", "high", "low", "close", "tick_volume", "spread_points", "spread_price");

   long total = 0;
   datetime last_written = 0;
   datetime first_written = 0;
   datetime cursor = from;
   while(cursor <= to)
   {
      datetime chunk_to = (datetime)((long)cursor + 31 * 86400 - 1);
      if(chunk_to > to) chunk_to = to;
      MqlRates rates[];
      ResetLastError();
      int copied = CopyRates(sym, PERIOD_M1, cursor, chunk_to, rates);
      if(copied < 0)
      {
         // Do NOT abort the whole symbol: some symbols (e.g. crypto) have no
         // history in the earliest chunks. Skip this chunk and keep going;
         // the export then starts at the first chunk that has bars.
         Print("  CopyRates failed ", sym, " chunk ", TimeToString(cursor), " (", GetLastError(),
               "; skipping chunk - history may start later)");
         cursor = (datetime)((long)chunk_to + 60);
         continue;
      }
      for(int i = 0; i < copied; i++)
      {
         if(rates[i].time <= last_written) continue; // chunk-boundary dedupe
         last_written = rates[i].time;
         if(first_written == 0) first_written = rates[i].time;
         datetime utc = (datetime)((long)rates[i].time - server_offset_seconds);
         MqlDateTime dt; TimeToStruct(utc, dt);
         string ts = StringFormat("%04d-%02d-%02d %02d:%02d:%02d",
                                  dt.year, dt.mon, dt.day, dt.hour, dt.min, dt.sec);
         FileWrite(f, ts,
                   DoubleToString(rates[i].open,  digits),
                   DoubleToString(rates[i].high,  digits),
                   DoubleToString(rates[i].low,   digits),
                   DoubleToString(rates[i].close, digits),
                   IntegerToString((long)rates[i].tick_volume),
                   IntegerToString((long)rates[i].spread),
                   DoubleToString((double)rates[i].spread * point, digits));
         total++;
      }
      cursor = (datetime)((long)chunk_to + 60);
   }
   FileClose(f);

   if(total <= 0)
   {
      Print("  skip ", sym, " (0 M1 bars in range; open its M1 chart & scroll back)");
      return false;
   }
   if(!WriteSpec(sym, fname, point, digits, server_offset_seconds))
      Print("  warning: spec sidecar failed for ", sym, ": ", GetLastError());
   Print("  exported ", sym, ": ", total, " M1 bars ", TimeToString(first_written),
         " .. ", TimeToString(last_written), " -> ", fname);
   return true;
}

void OnStart()
{
   datetime to = (InpTo > 0 ? InpTo : TimeCurrent());
   datetime from = InpFrom;
   if(from <= 0) from = (datetime)((long)to - (long)InpDays * 86400);
   if(from >= to) { Print("Bad range: InpFrom must be before InpTo/now."); return; }
   long server_offset_seconds = InpServerOffsetAuto
      ? (long)(TimeCurrent() - TimeGMT())
      : (long)((double)InpServerOffsetHours * 3600.0);
   Print("server_time -> UTC offset: ", (int)server_offset_seconds, "s (",
         (InpServerOffsetAuto ? "AUTO from TimeGMT - can be wrong" : "FIXED input"), ")");
   if(InpPrintInputs)
   {
      // One line per input, printed by the build that is actually running: if
      // this line is missing from Experts, the .ex5 is older than the source.
      Print("BUILD ", __FILE__, " v", "2026.12.12", " — inputs of THIS .ex5:");
      Print("  InpFrom=", TimeToString(InpFrom), " InpTo=", TimeToString(InpTo),
            " InpDays=", InpDays);
      Print("  InpSymbols=", InpSymbols, " InpSuffix=", InpSuffix);
      Print("  InpServerOffsetHours=", DoubleToString(InpServerOffsetHours, 2),
            " InpServerOffsetAuto=", (InpServerOffsetAuto ? "true" : "false"));
      Print("  (a dialog with fewer than 8 rows runs an OLDER .ex5: ",
            "cp + compile with bash scripts/setup_mql5)");
   }
   if(InpFrom > 0 && InpDays != 1096)
      Print("note: InpDays is ignored because InpFrom is set (InpFrom=",
            TimeToString(InpFrom), ") — one of the two decides the range");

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
         string s = parts[i]; StringTrimLeft(s); StringTrimRight(s);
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

   Print("Exporting ", n, " symbols, M1 ", TimeToString(from), " .. ", TimeToString(to),
         " (server time; written as UTC with current offset) ...");
   int ok = 0;
   for(int i = 0; i < n; i++)
   {
      if(StringLen(syms[i]) == 0) continue;
      if(ExportOne(syms[i], from, to, server_offset_seconds)) ok++;
   }
   string dataPath = TerminalInfoString(TERMINAL_DATA_PATH);
   Print("DONE: ", ok, "/", n, " symbols exported to ", dataPath, "\\MQL5\\Files\\");
   Print("Copy the *_m1_2024_2026.csv and *_m1_2024_2026.spec.json files (or the whole Files folder) back for the audit.");
}
//+------------------------------------------------------------------+
