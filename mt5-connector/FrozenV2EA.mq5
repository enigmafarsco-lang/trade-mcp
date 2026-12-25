//+------------------------------------------------------------------+
//| FrozenV2EA.mq5 -- dedicated FROZEN_V2 paper bridge for MetaTrader 5|
//+------------------------------------------------------------------+
//| Built fresh for FROZEN_V2 Arm A / Arm B.  Does NOT share files,     |
//| state, magic numbers or symbols with any other system.             |
//|                                                                    |
//| Wire protocol (file transport, no SocketConnect / WebRequest):     |
//|   MQL5\Files\<InpDir>\in\<id>.json   Python -> EA request          |
//|   MQL5\Files\<InpDir>\out\<id>.json  EA -> Python response         |
//|   MQL5\Files\<InpDir>\status.json    EA heartbeat                  |
//|                                                                    |
//| Safety:                                                            |
//|   * InpAllowTrading defaults to false (hard switch in the EA)      |
//|   * InpDemoOnly=true refuses any non-demo account                  |
//|   * InpExpectedLogin>0 locks the EA to one demo account login      |
//|   * only InpSymbol and InpMagic are tradable; no SL/TP is sent      |
//+------------------------------------------------------------------+
#property strict
#property version   "1.00"
#property description "FROZEN_V2 dedicated MT5 paper bridge (demo only, file transport)"

input string InpDir           = "frozen_v2";   // dedicated folder inside MQL5\Files
input string InpSymbol        = "XAUUSD_i";    // the only tradable symbol
input long   InpExpectedLogin = 0;             // if >0, lock to this account login
input int    InpMagic         = 20261207;      // dedicated magic (Arm A / Arm B)
input bool   InpAllowTrading  = false;         // HARD SWITCH: false => no orders
input bool   InpDemoOnly      = true;          // refuse non-demo accounts
input int    InpPollMs        = 150;           // inbox scan interval (ms)
input int    InpStatusMs      = 1000;          // status.json refresh (ms)
input int    InpDeviation     = 30;            // max slippage (points)
input int    InpMaxPerTick    = 8;             // max requests per timer tick
input bool   InpVerbose       = true;          // log every command

#define EA_NAME    "FrozenV2EA"
#define EA_VERSION "1.00"
#define DONE_CAP   500

string g_done[DONE_CAP];
int    g_doneCount = 0;
string g_errCode = "";
string g_errMsg  = "";
long   g_retcode = 0;
string g_retdesc = "";
ulong  g_order   = 0;
ulong  g_deal    = 0;
double g_resVol  = 0.0;
double g_resPx   = 0.0;
uint   g_lastStatus = 0;

bool AlreadyHandled(const string name)
{
   for(int i = 0; i < g_doneCount && i < DONE_CAP; i++)
      if(g_done[i] == name) return true;
   return false;
}
void MarkHandled(const string name)
{
   g_done[g_doneCount % DONE_CAP] = name;
   g_doneCount++;
}

//+------------------------------------------------------------------+
//| Tiny flat-JSON helpers                                            |
//+------------------------------------------------------------------+
string JEsc(const string s)
{
   string out = "";
   int n = StringLen(s);
   for(int i = 0; i < n; i++)
   {
      ushort c = StringGetCharacter(s, i);
      if(c == '"')       out += "\\\"";
      else if(c == '\\') out += "\\\\";
      else if(c == '\n') out += "\\n";
      else if(c == '\r') out += "\\r";
      else if(c == '\t') out += "\\t";
      else if(c < 32)    out += " ";
      else               out += ShortToString(c);
   }
   return out;
}
string JS(const string v)   { return "\"" + JEsc(v) + "\""; }
string JN(const double v, const int d) { return DoubleToString(v, d); }
string JI(const long v)     { return (string)v; }
string JB(const bool v)     { return v ? "true" : "false"; }
string AddField(const string acc, const string item)
{
   if(StringLen(acc) == 0) return item;
   return acc + "," + item;
}

int ValueStart(const string js, const string key)
{
   string needle = "\"" + key + "\"";
   int p = StringFind(js, needle);
   if(p < 0) return -1;
   p += StringLen(needle);
   int n = StringLen(js);
   while(p < n)
   {
      ushort c = StringGetCharacter(js, p);
      if(c == ' ' || c == '\t' || c == '\r' || c == '\n' || c == ':') p++;
      else break;
   }
   if(p >= n) return -1;
   return p;
}
string GetStr(const string js, const string key, const string def)
{
   int p = ValueStart(js, key);
   if(p < 0) return def;
   if(StringGetCharacter(js, p) != '"') return def;
   p++;
   string out = "";
   int n = StringLen(js);
   while(p < n)
   {
      ushort c = StringGetCharacter(js, p);
      if(c == '"') return out;
      if(c == '\\' && p + 1 < n)
      {
         ushort e = StringGetCharacter(js, p + 1);
         if(e == 'n')      out += "\n";
         else if(e == 't') out += "\t";
         else if(e == 'r') out += "\r";
         else              out += ShortToString(e);
         p += 2;
         continue;
      }
      out += ShortToString(c);
      p++;
   }
   return out;
}
double GetNum(const string js, const string key, const double def)
{
   int p = ValueStart(js, key);
   if(p < 0) return def;
   int n = StringLen(js);
   string t = "";
   while(p < n)
   {
      ushort c = StringGetCharacter(js, p);
      if((c >= '0' && c <= '9') || c == '-' || c == '+' || c == '.' || c == 'e' || c == 'E')
      {
         t += ShortToString(c);
         p++;
      }
      else break;
   }
   if(StringLen(t) == 0) return def;
   return StringToDouble(t);
}
long GetLong(const string js, const string key, const long def)
{
   return (long)GetNum(js, key, (double)def);
}
bool GetBool(const string js, const string key, const bool def)
{
   int p = ValueStart(js, key);
   if(p < 0) return def;
   if(StringSubstr(js, p, 4) == "true")  return true;
   if(StringSubstr(js, p, 5) == "false") return false;
   return def;
}

//+------------------------------------------------------------------+
//| File transport                                                   |
//+------------------------------------------------------------------+
string InFolder()  { return InpDir + "\\in"; }
string OutFolder() { return InpDir + "\\out"; }

void EnsureFolders()
{
   FolderCreate(InpDir);
   FolderCreate(InpDir + "\\in");
   FolderCreate(InpDir + "\\out");
}
string ReadTextFile(const string name)
{
   int h = FileOpen(name, FILE_READ | FILE_BIN);
   if(h == INVALID_HANDLE) return "";
   ulong size = FileSize(h);
   if(size == 0 || size > 4 * 1024 * 1024) { FileClose(h); return ""; }
   uchar buf[];
   ArrayResize(buf, (int)size);
   int got = (int)FileReadArray(h, buf);
   FileClose(h);
   if(got <= 0) return "";
   string text = CharArrayToString(buf, 0, got, CP_UTF8);
   StringTrimLeft(text);
   StringTrimRight(text);
   return text;
}
bool WriteTextFile(const string name, const string text)
{
   int h = FileOpen(name, FILE_WRITE | FILE_BIN);
   if(h == INVALID_HANDLE) return false;
   bool ok = true;
   int len = StringLen(text);
   if(len > 0)
   {
      uchar buf[];
      int n = StringToCharArray(text, buf, 0, WHOLE_ARRAY, CP_UTF8);
      if(n > 0) n--;                       // drop trailing zero
      if(n > 0 && (int)FileWriteArray(h, buf, 0, n) != n) ok = false;
   }
   FileClose(h);
   return ok;
}
void DeleteQuiet(const string name) { ResetLastError(); FileDelete(name); }

//+------------------------------------------------------------------+
//| Safety guards                                                    |
//+------------------------------------------------------------------+
bool IsDemoAccount()
{
   return (ENUM_ACCOUNT_TRADE_MODE)AccountInfoInteger(ACCOUNT_TRADE_MODE)
          == ACCOUNT_TRADE_MODE_DEMO;
}
bool AccountGuard(const string where)
{
   if(InpDemoOnly && !IsDemoAccount())
   {
      g_errCode = "not_demo";
      g_errMsg  = "FROZEN_V2 paper bridge refuses non-demo accounts";
      PrintFormat("[%s] %s: %s", EA_NAME, where, g_errMsg);
      return false;
   }
   if(InpExpectedLogin > 0 && AccountInfoInteger(ACCOUNT_LOGIN) != InpExpectedLogin)
   {
      g_errCode = "wrong_account";
      g_errMsg  = StringFormat("expected login %I64d, connected to %I64d",
                               InpExpectedLogin, AccountInfoInteger(ACCOUNT_LOGIN));
      PrintFormat("[%s] %s: %s", EA_NAME, where, g_errMsg);
      return false;
   }
   return true;
}
bool TradingAllowed(const string where)
{
   if(!AccountGuard(where)) return false;
   if(!InpAllowTrading)
   {
      g_errCode = "trading_disabled";
      g_errMsg  = "InpAllowTrading=false in FrozenV2EA inputs";
      return false;
   }
   if(!(bool)MQLInfoInteger(MQL_TRADE_ALLOWED) ||
      !(bool)TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) ||
      !(bool)AccountInfoInteger(ACCOUNT_TRADE_ALLOWED) ||
      !(bool)AccountInfoInteger(ACCOUNT_TRADE_EXPERT))
   {
      g_errCode = "trading_disabled";
      g_errMsg  = "AutoTrading / algo trading disabled in MT5";
      return false;
   }
   return true;
}
bool RetcodeOk(const long rc)
{
   return rc == TRADE_RETCODE_DONE || rc == TRADE_RETCODE_PLACED ||
          rc == TRADE_RETCODE_DONE_PARTIAL;
}
ENUM_ORDER_TYPE_FILLING FillMode(const string symbol)
{
   long fm = SymbolInfoInteger(symbol, SYMBOL_FILLING_MODE);
   if((fm & SYMBOL_FILLING_FOK) != 0)  return ORDER_FILLING_FOK;
   if((fm & SYMBOL_FILLING_IOC) != 0)  return ORDER_FILLING_IOC;
   return ORDER_FILLING_RETURN;
}
double BidOf(const string symbol) { return SymbolInfoDouble(symbol, SYMBOL_BID); }
double AskOf(const string symbol) { return SymbolInfoDouble(symbol, SYMBOL_ASK); }
void ClearRequest(MqlTradeRequest &rq)
{
   ZeroMemory(rq);
}
ulong SendTradeRequest(MqlTradeRequest &req)
{
   MqlTradeResult res;
   ZeroMemory(res);
   ResetLastError();
   bool sent = OrderSend(req, res);
   g_retcode = (long)res.retcode;
   g_retdesc = res.comment;
   g_order   = res.order;
   g_deal    = res.deal;
   g_resVol  = res.volume;
   g_resPx   = res.price;
   if(!sent && g_retcode == 0)
   {
      g_retcode = (long)GetLastError();
      g_retdesc = "OrderSend failed without a retcode";
   }
   return res.order;
}

//+------------------------------------------------------------------+
//| Command handlers                                                 |
//+------------------------------------------------------------------+
string TradeResultJson(const ulong ticket)
{
   string b = "";
   b = AddField(b, "\"retcode\":" + JI(g_retcode));
   b = AddField(b, "\"retcode_text\":" + JS(g_retdesc));
   b = AddField(b, "\"order\":" + JI((long)g_order));
   b = AddField(b, "\"deal\":" + JI((long)g_deal));
   b = AddField(b, "\"ticket\":" + JI((long)ticket));
   b = AddField(b, "\"volume\":" + JN(g_resVol, 4));
   b = AddField(b, "\"price\":" + JN(g_resPx, 8));
   return "{" + b + "}";
}
string ErrorJson()
{
   return "{\"ok\":false,\"error\":" + JS(g_errCode) +
          ",\"error_text\":" + JS(g_errMsg) + "}";
}

string DataPing()
{
   string b = "";
   b = AddField(b, "\"ok\":true");
   b = AddField(b, "\"ea\":" + JS(EA_NAME));
   b = AddField(b, "\"version\":" + JS(EA_VERSION));
   b = AddField(b, "\"dir\":" + JS(InpDir));
   b = AddField(b, "\"login\":" + JI(AccountInfoInteger(ACCOUNT_LOGIN)));
   b = AddField(b, "\"demo\":" + JB(IsDemoAccount()));
   b = AddField(b, "\"trade_mode\":" + JI((long)AccountInfoInteger(ACCOUNT_TRADE_MODE)));
   b = AddField(b, "\"server\":" + JS(AccountInfoString(ACCOUNT_SERVER)));
   b = AddField(b, "\"server_epoch\":" + JI((long)TimeCurrent()));
   b = AddField(b, "\"utc_epoch\":" + JI((long)TimeGMT()));
   b = AddField(b, "\"allow_trading\":" + JB(InpAllowTrading));
   b = AddField(b, "\"magic\":" + JI((long)InpMagic));
   b = AddField(b, "\"symbol\":" + JS(InpSymbol));
   return "{" + b + "}";
}
string DataAccount()
{
   if(!AccountGuard("account")) return "";
   string b = "";
   b = AddField(b, "\"ok\":true");
   b = AddField(b, "\"login\":" + JI(AccountInfoInteger(ACCOUNT_LOGIN)));
   b = AddField(b, "\"demo\":" + JB(IsDemoAccount()));
   b = AddField(b, "\"trade_mode\":" + JI((long)AccountInfoInteger(ACCOUNT_TRADE_MODE)));
   b = AddField(b, "\"balance\":" + JN(AccountInfoDouble(ACCOUNT_BALANCE), 2));
   b = AddField(b, "\"equity\":" + JN(AccountInfoDouble(ACCOUNT_EQUITY), 2));
   b = AddField(b, "\"margin\":" + JN(AccountInfoDouble(ACCOUNT_MARGIN), 2));
   b = AddField(b, "\"margin_free\":" + JN(AccountInfoDouble(ACCOUNT_MARGIN_FREE), 2));
   b = AddField(b, "\"leverage\":" + JI((long)AccountInfoInteger(ACCOUNT_LEVERAGE)));
   b = AddField(b, "\"currency\":" + JS(AccountInfoString(ACCOUNT_CURRENCY)));
   b = AddField(b, "\"server\":" + JS(AccountInfoString(ACCOUNT_SERVER)));
   b = AddField(b, "\"company\":" + JS(AccountInfoString(ACCOUNT_COMPANY)));
   b = AddField(b, "\"name\":" + JS(AccountInfoString(ACCOUNT_NAME)));
   b = AddField(b, "\"server_epoch\":" + JI((long)TimeCurrent()));
   return "{" + b + "}";
}
string DataSymbolInfo(const string symbol)
{
   if(!SymbolSelect(symbol, true))
   {
      g_errCode = "unknown_symbol";
      g_errMsg  = "symbol not found: " + symbol;
      return "";
   }
   long digits = SymbolInfoInteger(symbol, SYMBOL_DIGITS);
   string b = "";
   b = AddField(b, "\"ok\":true");
   b = AddField(b, "\"symbol\":" + JS(symbol));
   b = AddField(b, "\"digits\":" + JI(digits));
   b = AddField(b, "\"point\":" + JN(SymbolInfoDouble(symbol, SYMBOL_POINT), (int)digits));
   b = AddField(b, "\"tick_size\":" + JN(SymbolInfoDouble(symbol, SYMBOL_TRADE_TICK_SIZE), (int)digits));
   b = AddField(b, "\"tick_value\":" + JN(SymbolInfoDouble(symbol, SYMBOL_TRADE_TICK_VALUE), 4));
   b = AddField(b, "\"volume_min\":" + JN(SymbolInfoDouble(symbol, SYMBOL_VOLUME_MIN), 4));
   b = AddField(b, "\"volume_max\":" + JN(SymbolInfoDouble(symbol, SYMBOL_VOLUME_MAX), 4));
   b = AddField(b, "\"volume_step\":" + JN(SymbolInfoDouble(symbol, SYMBOL_VOLUME_STEP), 4));
   b = AddField(b, "\"trade_mode\":" + JI((long)SymbolInfoInteger(symbol, SYMBOL_TRADE_MODE)));
   b = AddField(b, "\"bid\":" + JN(BidOf(symbol), (int)digits));
   b = AddField(b, "\"ask\":" + JN(AskOf(symbol), (int)digits));
   b = AddField(b, "\"spread_points\":" + JI((long)SymbolInfoInteger(symbol, SYMBOL_SPREAD)));
   return "{" + b + "}";
}
string DataTick(const string symbol)
{
   if(!SymbolSelect(symbol, true))
   {
      g_errCode = "unknown_symbol";
      g_errMsg  = "symbol not found: " + symbol;
      return "";
   }
   MqlTick t;
   if(!SymbolInfoTick(symbol, t))
   {
      g_errCode = "tick_unavailable";
      g_errMsg  = "SymbolInfoTick failed for " + symbol;
      return "";
   }
   long digits = SymbolInfoInteger(symbol, SYMBOL_DIGITS);
   string b = "";
   b = AddField(b, "\"ok\":true");
   b = AddField(b, "\"symbol\":" + JS(symbol));
   b = AddField(b, "\"bid\":" + JN(t.bid, (int)digits));
   b = AddField(b, "\"ask\":" + JN(t.ask, (int)digits));
   b = AddField(b, "\"time\":" + JI((long)t.time));
   b = AddField(b, "\"time_msc\":" + JI((long)t.time_msc));
   b = AddField(b, "\"spread\":" + JN(t.ask - t.bid, (int)digits));
   return "{" + b + "}";
}
string DataPositions()
{
   string parts = "";
   int total = PositionsTotal();
   for(int i = 0; i < total; i++)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if((long)PositionGetInteger(POSITION_MAGIC) != (long)InpMagic) continue;
      string b = "";
      b = AddField(b, "\"ticket\":" + JI((long)ticket));
      b = AddField(b, "\"symbol\":" + JS(PositionGetString(POSITION_SYMBOL)));
      b = AddField(b, "\"type\":" + JI((long)PositionGetInteger(POSITION_TYPE)));
      b = AddField(b, "\"volume\":" + JN(PositionGetDouble(POSITION_VOLUME), 4));
      b = AddField(b, "\"price_open\":" + JN(PositionGetDouble(POSITION_PRICE_OPEN), 8));
      b = AddField(b, "\"price_current\":" + JN(PositionGetDouble(POSITION_PRICE_CURRENT), 8));
      b = AddField(b, "\"sl\":" + JN(PositionGetDouble(POSITION_SL), 8));
      b = AddField(b, "\"tp\":" + JN(PositionGetDouble(POSITION_TP), 8));
      b = AddField(b, "\"magic\":" + JI((long)PositionGetInteger(POSITION_MAGIC)));
      b = AddField(b, "\"comment\":" + JS(PositionGetString(POSITION_COMMENT)));
      b = AddField(b, "\"swap\":" + JN(PositionGetDouble(POSITION_SWAP), 2));
      b = AddField(b, "\"profit\":" + JN(PositionGetDouble(POSITION_PROFIT), 2));
      b = AddField(b, "\"time\":" + JI((long)PositionGetInteger(POSITION_TIME)));
      parts = AddField(parts, "{" + b + "}");
   }
   return "{\"ok\":true,\"positions\":[" + parts + "]}";
}
string DataHistoryDeals(const string req)
{
   long from = GetLong(req, "from", 0);
   long to   = GetLong(req, "to", 0);
   string parts = "";
   int total = HistoryDealsTotal();
   for(int i = total - 1; i >= 0; i--)
   {
      ulong ticket = HistoryDealSelect(i);
      if(ticket == 0) continue;
      if((long)HistoryDealGetInteger(DEAL_MAGIC) != (long)InpMagic) continue;
      long t = (long)HistoryDealGetInteger(DEAL_TIME);
      if(from > 0 && t < from) continue;
      if(to > 0 && t > to) continue;
      string b = "";
      b = AddField(b, "\"ticket\":" + JI((long)ticket));
      b = AddField(b, "\"position_id\":" + JI((long)HistoryDealGetInteger(DEAL_POSITION_ID)));
      b = AddField(b, "\"symbol\":" + JS(HistoryDealGetString(DEAL_SYMBOL)));
      b = AddField(b, "\"type\":" + JI((long)HistoryDealGetInteger(DEAL_TYPE)));
      b = AddField(b, "\"volume\":" + JN(HistoryDealGetDouble(DEAL_VOLUME), 4));
      b = AddField(b, "\"price\":" + JN(HistoryDealGetDouble(DEAL_PRICE), 8));
      b = AddField(b, "\"profit\":" + JN(HistoryDealGetDouble(DEAL_PROFIT), 2));
      b = AddField(b, "\"swap\":" + JN(HistoryDealGetDouble(DEAL_SWAP), 2));
      b = AddField(b, "\"commission\":" + JN(HistoryDealGetDouble(DEAL_COMMISSION), 2));
      b = AddField(b, "\"magic\":" + JI((long)HistoryDealGetInteger(DEAL_MAGIC)));
      b = AddField(b, "\"time\":" + JI(t));
      b = AddField(b, "\"comment\":" + JS(HistoryDealGetString(DEAL_COMMENT)));
      parts = AddField(parts, "{" + b + "}");
   }
   return "{\"ok\":true,\"deals\":[" + parts + "]}";
}

string DataTradeOpen(const string req)
{
   if(!TradingAllowed("trade_open")) return "";
   string symbol = GetStr(req, "symbol", InpSymbol);
   string side   = GetStr(req, "side", "buy");
   double volume = GetNum(req, "volume", 0.01);
   long magic    = GetLong(req, "magic", InpMagic);
   long dev      = GetLong(req, "deviation", InpDeviation);
   string comment = GetStr(req, "comment", "frozen_v2");

   if(symbol != InpSymbol)
   {
      g_errCode = "wrong_symbol";
      g_errMsg  = "only " + InpSymbol + " is tradable by this EA";
      return "";
   }
   if(magic != (long)InpMagic)
   {
      g_errCode = "wrong_magic";
      g_errMsg  = "only magic " + JI((long)InpMagic) + " is allowed";
      return "";
   }
   if(side != "buy" && side != "sell")
   {
      g_errCode = "bad_request";
      g_errMsg  = "side must be 'buy' or 'sell'";
      return "";
   }
   if(!SymbolSelect(symbol, true))
   {
      g_errCode = "unknown_symbol";
      g_errMsg  = "symbol not found: " + symbol;
      return "";
   }
   double vmin = SymbolInfoDouble(symbol, SYMBOL_VOLUME_MIN);
   double vmax = SymbolInfoDouble(symbol, SYMBOL_VOLUME_MAX);
   double vstep = SymbolInfoDouble(symbol, SYMBOL_VOLUME_STEP);
   if(volume < vmin || volume > vmax)
   {
      g_errCode = "bad_volume";
      g_errMsg  = StringFormat("volume %.4f outside %.4f-%.4f", volume, vmin, vmax);
      return "";
   }
   if(vstep > 0.0)
      volume = NormalizeDouble(MathFloor(volume / vstep + 1e-8) * vstep, 4);

   MqlTradeRequest rq;
   ClearRequest(rq);
   rq.action       = TRADE_ACTION_DEAL;
   rq.symbol       = symbol;
   rq.volume       = volume;
   rq.sl           = 0.0;               // FROZEN_V2 never sends SL
   rq.tp           = 0.0;               // FROZEN_V2 never sends TP
   rq.magic        = (ulong)InpMagic;
   rq.deviation    = (ulong)(dev > 0 ? dev : InpDeviation);
   rq.comment      = comment;
   rq.type_filling = FillMode(symbol);
   if(side == "buy")
   {
      rq.type  = ORDER_TYPE_BUY;
      rq.price = AskOf(symbol);
   }
   else
   {
      rq.type  = ORDER_TYPE_SELL;
      rq.price = BidOf(symbol);
   }
   ulong order = SendTradeRequest(rq);
   ulong ticket = (g_deal > 0) ? g_deal : order;
   if(!RetcodeOk(g_retcode))
   {
      g_errCode = "broker_rejected";
      g_errMsg  = g_retdesc;
      return "";
   }
   return "{\"ok\":true," + TradeResultJson(ticket).Substr(1);
}

string ClosePositionByTicket(const long ticket)
{
   if(!TradingAllowed("trade_close")) return "";
   ulong pos = 0;
   int total = PositionsTotal();
   for(int i = 0; i < total; i++)
   {
      ulong t = PositionGetTicket(i);
      if((long)t == ticket) { pos = t; break; }
   }
   if(pos == 0)
   {
      g_errCode = "position_not_found";
      g_errMsg  = "ticket " + JI(ticket) + " not found";
      return "";
   }
   if((long)PositionGetInteger(POSITION_MAGIC) != (long)InpMagic)
   {
      g_errCode = "wrong_magic";
      g_errMsg  = "ticket " + JI(ticket) + " does not belong to magic " + JI((long)InpMagic);
      return "";
   }
   string symbol = PositionGetString(POSITION_SYMBOL);
   long type = (long)PositionGetInteger(POSITION_TYPE);
   double volume = PositionGetDouble(POSITION_VOLUME);
   MqlTradeRequest rq;
   ClearRequest(rq);
   rq.action       = TRADE_ACTION_DEAL;
   rq.position     = pos;
   rq.symbol       = symbol;
   rq.volume       = volume;
   rq.magic        = (ulong)InpMagic;
   rq.deviation    = (ulong)InpDeviation;
   rq.type_filling = FillMode(symbol);
   rq.type         = (type == POSITION_TYPE_BUY) ? ORDER_TYPE_SELL : ORDER_TYPE_BUY;
   rq.price        = (type == POSITION_TYPE_BUY) ? BidOf(symbol) : AskOf(symbol);
   ulong order = SendTradeRequest(rq);
   if(!RetcodeOk(g_retcode))
   {
      g_errCode = "broker_rejected";
      g_errMsg  = g_retdesc;
      return "";
   }
   return "{\"ok\":true," + TradeResultJson((g_deal > 0) ? g_deal : order).Substr(1);
}

string DataFlatten()
{
   if(!TradingAllowed("flatten")) return "";
   string closed = "";
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong t = PositionGetTicket(i);
      if(t == 0) continue;
      if((long)PositionGetInteger(POSITION_MAGIC) != (long)InpMagic) continue;
      string res = ClosePositionByTicket((long)t);
      closed = AddField(closed, "{\"ticket\":" + JI((long)t) + ",\"result\":" + res + "}");
   }
   return "{\"ok\":true,\"closed\":[" + closed + "]}";
}

string Dispatch(const string req)
{
   g_errCode = "";
   g_errMsg  = "";
   string cmd = GetStr(req, "cmd", "");
   string payload = "";
   if(cmd == "ping")               payload = DataPing();
   else if(cmd == "account")       payload = DataAccount();
   else if(cmd == "symbol_info")   payload = DataSymbolInfo(GetStr(req, "symbol", InpSymbol));
   else if(cmd == "tick")          payload = DataTick(GetStr(req, "symbol", InpSymbol));
   else if(cmd == "positions")     payload = DataPositions();
   else if(cmd == "history_deals") payload = DataHistoryDeals(req);
   else if(cmd == "trade_open")    payload = DataTradeOpen(req);
   else if(cmd == "trade_close")   payload = ClosePositionByTicket(GetLong(req, "ticket", 0));
   else if(cmd == "flatten")       payload = DataFlatten();
   else
   {
      g_errCode = "unknown_cmd";
      g_errMsg  = "unknown command: " + cmd;
   }
   if(StringLen(payload) == 0) return ErrorJson();
   return payload;
}

//+------------------------------------------------------------------+
//| Heartbeat + inbox loop                                           |
//+------------------------------------------------------------------+
void WriteStatus(const bool alive)
{
   string b = "";
   b = AddField(b, "\"alive\":" + JB(alive));
   b = AddField(b, "\"ea\":" + JS(EA_NAME));
   b = AddField(b, "\"version\":" + JS(EA_VERSION));
   b = AddField(b, "\"dir\":" + JS(InpDir));
   b = AddField(b, "\"login\":" + JI(AccountInfoInteger(ACCOUNT_LOGIN)));
   b = AddField(b, "\"demo\":" + JB(IsDemoAccount()));
   b = AddField(b, "\"magic\":" + JI((long)InpMagic));
   b = AddField(b, "\"symbol\":" + JS(InpSymbol));
   b = AddField(b, "\"allow_trading\":" + JB(InpAllowTrading));
   b = AddField(b, "\"server_epoch\":" + JI((long)TimeCurrent()));
   b = AddField(b, "\"utc_epoch\":" + JI((long)TimeGMT()));
   b = AddField(b, "\"updated_ms\":" + JI((long)GetTickCount64()));
   WriteTextFile(InpDir + "\\status.json", "{" + b + "}");
}

void PollInbox()
{
   string name;
   long handle = FileFindFirst(InFolder() + "\\*.json", name);
   if(handle == INVALID_HANDLE) return;
   int handled = 0;
   while(handled < InpMaxPerTick && FileFindNext(handle, name))
   {
      if(StringFind(name, ".tmp") >= 0) continue;
      string path = InFolder() + "\\" + name;
      string req = ReadTextFile(path);
      if(StringLen(req) == 0) continue;
      string id = GetStr(req, "id", "");
      if(StringLen(id) == 0) continue;
      if(AlreadyHandled(id)) { DeleteQuiet(path); continue; }
      MarkHandled(id);
      string resp = Dispatch(req);
      string out = "{\"id\":" + JS(id) + ",\"response\":" + resp + "}";
      string outTmp = OutFolder() + "\\" + id + ".json.tmp";
      string outPath = OutFolder() + "\\" + id + ".json";
      if(!WriteTextFile(outTmp, out))
      {
         DeleteQuiet(outTmp);
         continue;
      }
      DeleteQuiet(outPath);
      FileMove(outTmp, OutFolder(), id + ".json");
      if(InpVerbose)
         PrintFormat("[%s] cmd=%s id=%s", EA_NAME, GetStr(req, "cmd", ""), id);
      DeleteQuiet(path);
      handled++;
   }
   FileFindClose(handle);
}

int OnInit()
{
   EnsureFolders();
   WriteStatus(true);
   EventSetTimer(InpPollMs < 50 ? 50 : InpPollMs);
   PrintFormat("[%s] v%s ready dir=%s symbol=%s magic=%d login=%I64d demo=%s trading=%s",
               EA_NAME, EA_VERSION, InpDir, InpSymbol, InpMagic,
               AccountInfoInteger(ACCOUNT_LOGIN), IsDemoAccount() ? "YES" : "NO",
               InpAllowTrading ? "ENABLED" : "disabled");
   return INIT_SUCCEEDED;
}
void OnDeinit(const int reason)
{
   EventKillTimer();
   WriteStatus(false);
}
void OnTimer()
{
   EnsureFolders();
   uint now = GetTickCount64();
   if(now - g_lastStatus >= (uint)InpStatusMs)
   {
      g_lastStatus = now;
      WriteStatus(true);
   }
   PollInbox();
}
//+------------------------------------------------------------------+
