//+------------------------------------------------------------------+
//| GoldSpikePyramid.mq5                                              |
//| روش مالک، همان‌گونه که در اولِ چت تعریف کرده:                     |
//|   ۱) سطح حمایت/مقاومت = سقف/کف ۴ ساعتِ کندل‌های بسته‌ی M1          |
//|   ۲) وقتی تیک‌های ثانیه شتاب گرفتند و کندل M1 داشت سریع            |
//|      بزرگ می‌شد → فوراً وارد (وسط کندل)                               |
//|   ۳) هر ۱ دلار حرکت در جهت سود، یک پایه‌ی ۰.۱ لات اضافه (تا ۱۰)      |
//|   ۴) وقتی شتاب کند شد → همه‌ی پایه‌ها را با هم می‌بندد               |
//|   ۵) هرگز بیشتر از ۲۰ کندل M1 در معامله نمی‌ماند                     |
//|                                                                     |
//| فقط روی حساب DEMO کار می‌کند. اگر حساب DEMO نباشد، هرگونه سفارش      |
//| را رد می‌کند. هیچ سفارش واقعی نمی‌فرستد.                             |
//|                                                                     |
//| کامپایل: MetaEditor را باز کن (در MT5 دکمه‌ی F4) →                    |
//|   File → Open → این فایل را انتخاب کن → F7                           |
//| اجرا:   روی چارت XAUUSD (M1) بکش، AutoTrading را روشن کن           |
//+------------------------------------------------------------------+
#property version   "1.00"
#property description "روش مالک: شکستن سطح + شتاب تیک + پامید ۱۰ پایه (فقط DEMO)"
#include <Trade\Trade.mqh>

//------ پارامترها (همه قابل تنظیم‌اند) -------------------------------
input double Lot            = 0.1;   // حجم هر پایه
input int    LookHours      = 4;     // ساعت‌های گذشته برای سطح
input int    AccelWindowSec = 2;     // پنجره‌ی شتاب (ثانیه)
input double AccelPoints    = 0.4;   // حداقل حرکت در پنجره‌ی شتاب (دلار)
input double BarGrowX       = 2.0;   // "کندل سریع بزرگ می‌شود" = رنج ≥ ۲× میانه‌ی ۶۰ کندل بسته
input double LegStep        = 1.0;   // هر این‌قدر دلار در جهت سود، یک پایه‌ی دیگر
input int    MaxLegs        = 10;    // حداکثر پایه در هر تکان
input double StallSeconds   = 20;    // خروج وقتی این‌قدر ثانیه سقف/کف جدید نزدیم
input double GivebackPoints = 1.0;   // خروج با برگشت این‌قدر دلار از قله (۰ = غیرفعال)
input double MaxHoldSeconds = 150;   // حداکثر ماندن در معامله (ثانیه) = زیر ۲۰ کندل M1
input double CooldownSec    = 20;    // فاصلهٔ بین دو تکان
input bool   DEMO_ONLY      = true;  // اگر false شد، خطر!
input int    Magic          = 260612;
input string InpSessionHours = "13,14,15,1,2";  // ساعت‌های UTC مجاز (خالی = همیشه)
input bool   PushAlert      = false;             // اعلان به گوشی وقتی سبد باز/بسته می‌شود

//------ حالت داخلی --------------------------------------------------
CTrade   trade;
bool     g_blocked = false;    // حساب DEMO نیست
double   g_lvlHigh = 0.0;
double   g_lvlLow  = 0.0;
double   g_medRange= 1.0;
bool     g_levelsReady = false;

datetime g_curMinute = 0;
double   g_barHigh = 0.0;
double   g_barLow  = 0.0;

double   g_peak = 0.0;          // قله‌ی واقعی (برای لانگ: بیشترین bid؛ شورت: کمترین)
ulong    g_peakTimeMsc = 0;
double   g_lastLegPx = 0.0;
int      g_legs = 0;
int      g_side = 0;            // 1 = خرید، -1 = فروش
ulong    g_entryTimeMsc = 0;
ulong    g_cooldownUntil = 0;

// حلقه‌ی کوچک برای پنجره‌ی شتاب: 512 تیک آخر را نگه می‌داریم
#define RING 512
double g_ringPrice[RING];
ulong  g_ringMsc[RING];
int    g_ringHead  = 0;         // خانه‌ی بعدی برای نوشتن
int    g_ringCount = 0;

int    g_bursts = 0;
double g_basketPnlSum = 0.0;

// ساعت‌های UTC مجاز — خالی = همه‌ی ساعات
int    g_session[24];
bool   g_sessionAll = true;

void ParseSessions()
{
   ArrayInitialize(g_session, 0);
   string raw = StringTrimRight(StringTrimLeft(InpSessionHours));
   if(raw == "") { g_sessionAll = true; return; }
   g_sessionAll = false;
   string parts[];
   int n = StringSplit(raw, ',', parts);
   for(int i = 0; i < n; i++)
   {
      int h = (int)StringToInteger(StringTrimRight(StringTrimLeft(parts[i])));
      if(h >= 0 && h < 24) g_session[h] = 1;
   }
}

bool SessionOk()
{
   if(g_sessionAll) return true;
   MqlDateTime dt;
   TimeToStruct(TimeGMT(), dt);
   return g_session[dt.hour] == 1;
}

//+------------------------------------------------------------------+
void RingPush(ulong msc, double price)
{
   g_ringPrice[g_ringHead] = price;
   g_ringMsc[g_ringHead]   = msc;
   g_ringHead = (g_ringHead + 1) % RING;
   if(g_ringCount < RING) g_ringCount++;
}

// بیشترین جابه‌جاییِ امضاشده در پنجره‌ی شتاب (از قدیم به جدید)
double AccelWindowMove()
{
   if(g_ringCount < 2) return 0.0;
   ulong newestMsc = g_ringMsc[(g_ringHead - 1 + RING) % RING];
   ulong cutoff = newestMsc - (ulong)(AccelWindowSec * 1000);
   double oldest = g_ringPrice[(g_ringHead - 1 + RING) % RING];
   for(int k = 2; k <= g_ringCount; k++)
   {
      int idx = (g_ringHead - k + RING) % RING;
      if(g_ringMsc[idx] < cutoff) break;
      oldest = g_ringPrice[idx];
   }
   double newest = g_ringPrice[(g_ringHead - 1 + RING) % RING];
   return newest - oldest;
}

//+------------------------------------------------------------------+
int CountMyPositions()
{
   int c = 0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetString(POSITION_SYMBOL) == _Symbol
         && PositionGetInteger(POSITION_MAGIC) == Magic)
         c++;
   }
   return c;
}

void CloseAllMine(string why)
{
   double total = 0.0, comm = 0.0, swap = 0.0;
   int closed = 0;
   // اول سود/زیان را جمع کن، بعد ببند
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
      if(PositionGetInteger(POSITION_MAGIC) != Magic) continue;
      total += PositionGetDouble(POSITION_PROFIT);
      comm  += PositionGetDouble(POSITION_COMMISSION);
      swap  += PositionGetDouble(POSITION_SWAP);
   }
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
      if(PositionGetInteger(POSITION_MAGIC) != Magic) continue;
      if(trade.PositionClose(ticket)) closed++;
   }
   double net = total + comm + swap;
   g_basketPnlSum += net;
   g_bursts++;
   PrintFormat("[GoldSpikePyramid] بستن سبد (%s): %d پایه بسته شد | خالص = %.2f$ | مجموع تکان‌ها: %d | مجموع سود: %.2f$",
               why, closed, net, g_bursts, g_basketPnlSum);
   if(PushAlert)
      SendNotification(StringFormat("GoldSpikePyramid: سبد %s بسته شد — %+.2f$ (مجموع: %+.2f$)",
                                    why, net, g_basketPnlSum));
   g_legs = 0;
   g_side = 0;
   g_cooldownUntil = (ulong)TimeCurrent() + (ulong)CooldownSec;
}

//+------------------------------------------------------------------+
void RefreshLevels()
{
   // سطح از کندل‌های بسته (هرگز کندل جاری نه)
   MqlRates rr[];
   ArraySetAsSeries(rr, true);
   int need = LookHours * 60 + 2;
   int copied = CopyRates(_Symbol, PERIOD_M1, 1, need, rr);
   if(copied < 62)
   {
      g_levelsReady = false;
      return;
   }
   double hi = rr[1].high, lo = rr[1].low;
   for(int i = 2; i < copied; i++)
   {
      if(rr[i].high > hi) hi = rr[i].high;
      if(rr[i].low  < lo) lo = rr[i].low;
   }
   g_lvlHigh = hi;
   g_lvlLow  = lo;

   // میانه‌ی رنجِ ۶۰ کندلِ بسته‌ی قبل
   double ranges[60];
   for(int i = 0; i < 60; i++)
      ranges[i] = rr[i + 1].high - rr[i + 1].low;
   ArraySort(ranges);
   g_medRange = ranges[30];
   if(g_medRange <= 0.0) g_medRange = 0.1;
   g_levelsReady = true;
}

void OnNewMinute(datetime minute, double bid)
{
   g_curMinute = minute;
   g_barHigh = bid;
   g_barLow  = bid;
   RefreshLevels();
}

//+------------------------------------------------------------------+
string BlockReason()
{
   if(!DEMO_ONLY) return "";
   long mode = AccountInfoInteger(ACCOUNT_TRADE_MODE);
   if(mode != ACCOUNT_TRADE_MODE_DEMO)
      return "حساب DEMO نیست — سفارش نمی‌فرستم";
   return "";
}

bool OpenLeg(int side, double price, bool isFirst)
{
   if(g_blocked) return false;
   bool ok = false;
   if(side > 0) ok = trade.Buy(Lot, _Symbol, 0.0, 0.0, 0.0, "owner-spike-leg");
   else         ok = trade.Sell(Lot, _Symbol, 0.0, 0.0, 0.0, "owner-spike-leg");
   if(!ok)
   {
      PrintFormat("[GoldSpikePyramid] رد سفارش: %s", trade.ResultRetcodeDescription());
      return false;
   }
   if(isFirst)
   {
      g_entryTimeMsc = (ulong)TimeCurrent() * 1000;
      g_lastLegPx = price;
      g_peak = price;
      if(side > 0) g_peak = price; else g_peak = price;
      g_peakTimeMsc = (ulong)TimeCurrent() * 1000;
      g_side = side;
      g_legs = 1;
   }
   else
   {
      g_lastLegPx = price;
      g_legs++;
   }
   return true;
}

//+------------------------------------------------------------------+
int OnInit()
{
   trade.SetExpertMagicNumber(Magic);
   trade.SetTypeFillingBySymbol(_Symbol);
   g_blocked = false;
   string why = BlockReason();
   if(why != "")
   {
      g_blocked = true;
      PrintFormat("[GoldSpikePyramid] متوقف شد: %s", why);
      Alert("GoldSpikePyramid: " + why);
   }
   if(DEMO_ONLY && AccountInfoInteger(ACCOUNT_TRADE_MODE) != ACCOUNT_TRADE_MODE_DEMO)
   {
      g_blocked = true;
      Print("[GoldSpikePyramid] فقط روی حساب DEMO اجرا می‌شود.");
      return INIT_FAILED;
   }
   ParseSessions();
   PrintFormat("[GoldSpikePyramid] آماده. SYMBOL=%s | Lot=%.2f | سطح=%dساعت | شتاب=%.2f$ در %dث | حداکثر %d پایه | ساعت‌های مجاز UTC: %s",
               _Symbol, Lot, LookHours, AccelPoints, AccelWindowSec, MaxLegs,
               (g_sessionAll ? "همه" : InpSessionHours));
   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason)
{
   PrintFormat("[GoldSpikePyramid] بسته شد. تکان‌های کامل‌شده: %d | مجموع سود سبدها: %.2f$",
               g_bursts, g_basketPnlSum);
}

//+------------------------------------------------------------------+
void OnTick()
{
   if(g_blocked) return;

   MqlTick tick;
   if(!SymbolInfoTick(_Symbol, tick)) return;
   double bid = tick.bid, ask = tick.ask;
   ulong msc  = tick.time_msc;
   if(msc == 0) msc = (ulong)tick.time * 1000;

   datetime minute = (datetime)(tick.time - (tick.time % 60));
   if(g_curMinute == 0)
   {
      g_curMinute = minute;
      g_barHigh = bid;
      g_barLow  = bid;
      RefreshLevels();
   }
   else if(minute != g_curMinute)
   {
      g_curMinute = minute;
      g_barHigh = bid;
      g_barLow  = bid;
      RefreshLevels();
   }
   else
   {
      if(bid > g_barHigh) g_barHigh = bid;
      if(bid < g_barLow)  g_barLow  = bid;
   }

   RingPush(msc, bid);

   if(!g_levelsReady) return;

   double barRange = g_barHigh - g_barLow;
   bool fastBar = (barRange >= BarGrowX * g_medRange);
   double move = AccelWindowMove();
   bool accelUp   = (move >=  AccelPoints);
   bool accelDown = (move <= -AccelPoints);

   // --- مدیریت معامله‌ی باز -------------------------------------
   if(g_legs > 0)
   {
      int myCount = CountMyPositions();
      if(myCount == 0)   // همه چیزی توسط کاربر بسته شد — حالت را ریست کن
      {
         g_legs = 0;
         g_side = 0;
         g_cooldownUntil = (ulong)TimeCurrent() + (ulong)CooldownSec;
      }
      else
      {
         // قله و پایه‌های جدید
         if(g_side > 0)
         {
            if(bid > g_peak) { g_peak = bid; g_peakTimeMsc = msc; }
            if(bid - g_lastLegPx >= LegStep && g_legs < MaxLegs)
               OpenLeg(1, ask, false);
         }
         else
         {
            if(bid < g_peak) { g_peak = bid; g_peakTimeMsc = msc; }
            if(g_lastLegPx - bid >= LegStep && g_legs < MaxLegs)
               OpenLeg(-1, bid, false);
         }

         // خروج‌ها
         double giveback = 0.0;
         if(g_side > 0) giveback = g_peak - bid;
         else           giveback = bid - g_peak;

         bool exitGiveback = (GivebackPoints > 0.0 && giveback >= GivebackPoints);
         bool exitStall    = ((msc - g_peakTimeMsc) >= (ulong)(StallSeconds * 1000));
         bool exitMaxHold  = ((msc - g_entryTimeMsc) >= (ulong)(MaxHoldSeconds * 1000));

         if(exitGiveback)      CloseAllMine("برگشت از قله");
         else if(exitStall)    CloseAllMine("شتاب خوابید");
         else if(exitMaxHold)  CloseAllMine("نگهداری بیش از حد");
         return;
      }
   }

   // --- ورود: فقط وقتی هر سه شرط برقرار شوند ---------------------
   if(g_legs == 0 && (ulong)TimeCurrent() >= g_cooldownUntil && fastBar && SessionOk())
   {
      int side = 0;
      if(bid > g_lvlHigh && accelUp)        side = 1;
      else if(bid < g_lvlLow && accelDown)  side = -1;
      if(side != 0)
      {
         bool opened = OpenLeg(side, side > 0 ? ask : bid, true);
         if(opened && PushAlert)
            SendNotification(StringFormat("GoldSpikePyramid: %s %s — کندل سریع بزرگ شد",
                                          _Symbol, side > 0 ? "خرید" : "فروش"));
      }
   }
}
//+------------------------------------------------------------------+
