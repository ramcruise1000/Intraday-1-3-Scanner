#!/usr/bin/env python3
"""
Scanner V5R-Pro - Progressive RR Ladder System
1:1 → 1:2 → 1:5 RR | 15/30-Min Candles | Extended Session 09:30-14:30 IST
Self-Learning with 10-Day Adaptive Window
"""

import json
import os
import sys
import time
import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass
from enum import Enum
import pandas as pd
import numpy as np

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[logging.FileHandler('scanner_v5r_pro.log'), logging.StreamHandler()]
)
logger = logging.getLogger(__name__)


class RRStage(Enum):
    """Progressive RR stages"""
    RR_1_1 = "1:1"
    RR_1_2 = "1:2"
    RR_1_5 = "1:5"


@dataclass
class Signal:
    """Signal data structure"""
    symbol: str
    direction: str
    entry: float
    sl: float
    targets: List[float]  # [T1, T2, T3] for 1:1, 1:2, 1:5
    qty: int
    quality_score: float
    setup_type: str
    timeframe: str  # "15m" or "30m"
    stage: RRStage
    factors: Dict
    timestamp: str


class ScannerV5RPro:
    def __init__(self):
        self.version = "5.1.0"
        self.config = self._load_config()
        self.journal_path = "journal_v5r_pro/"
        self.trade_journal = f"{self.journal_path}trade_journal_v5r_pro.csv"
        self.daily_summary = f"{self.journal_path}daily_summary_v5r_pro.csv"
        self.learning_state = f"{self.journal_path}learning_state_v5r_pro.json"
        self.scan_start = "09:30"
        self.scan_end = "14:30"
        self.capital = self.config.get('capital', 20000)
        self.risk_amount = self.config.get('risk_amount', 200)
        self.lookback_days = 10

        # Progressive RR configuration
        self.rr_stages = [1.0, 2.0, 5.0]  # 1:1, 1:2, 1:5
        self.min_quality_base = 6.5  # Base quality for 1:1
        self.min_quality_step = 0.5  # Additional quality needed per stage

        self._init_journal()
        self._load_learning_state()

    def _load_config(self):
        config = {}
        if os.path.exists('config_v5r_pro.json'):
            with open('config_v5r_pro.json', 'r') as f:
                config = json.load(f)
        config['capital'] = float(os.getenv('SCANNER_V5R_CAPITAL', config.get('capital', 20000)))
        config['risk_amount'] = float(os.getenv('SCANNER_V5R_RISK', config.get('risk_amount', 200)))
        config['telegram_token'] = os.getenv('TELEGRAM_BOT_TOKEN_V5R', config.get('telegram_token', ''))
        config['telegram_chat'] = os.getenv('TELEGRAM_CHAT_ID_V5R', config.get('telegram_chat', ''))
        return config

    def _init_journal(self):
        os.makedirs(self.journal_path, exist_ok=True)
        if not os.path.exists(self.trade_journal):
            pd.DataFrame(columns=[
                'TradeID', 'Timestamp', 'Symbol', 'Direction', 'Entry', 'SL',
                'Target_1_1', 'Target_1_2', 'Target_1_5', 'Qty', 'Quality_Score',
                'Setup_Type', 'Timeframe', 'Stage', 'Status', 'Exit_Price',
                'Exit_Stage', 'PnL_R', 'PnL_Rs', 'Exit_Reason', 'DayOfWeek',
                'Hour', 'Factors'
            ]).to_csv(self.trade_journal, index=False)
        if not os.path.exists(self.daily_summary):
            pd.DataFrame(columns=[
                'Date', 'Trades_Taken', 'Stage_1_1_Wins', 'Stage_1_2_Wins',
                'Stage_1_5_Wins', 'Win_Rate', 'Net_R', 'Net_Rs',
                'Avg_Quality', 'Best_Setup', 'Verdict'
            ]).to_csv(self.daily_summary, index=False)

    def _load_learning_state(self):
        if os.path.exists(self.learning_state):
            with open(self.learning_state, 'r') as f:
                self.learning = json.load(f)
        else:
            self.learning = {
                'setup_performance': {},
                'hourly_performance': {},
                'symbol_performance': {},
                'stage_performance': {'1:1': {'trades': 0, 'wins': 0}, '1:2': {'trades': 0, 'wins': 0}, '1:5': {'trades': 0, 'wins': 0}},
                'last_updated': None
            }

    def _save_learning_state(self):
        self.learning['last_updated'] = datetime.now().isoformat()
        with open(self.learning_state, 'w') as f:
            json.dump(self.learning, f, indent=2)

    def get_timeframe_for_hour(self) -> str:
        """Select timeframe based on time of day"""
        hour = datetime.now().hour
        minute = datetime.now().minute

        # 9:30-10:30: Use 15m for early momentum
        if hour == 9 or (hour == 10 and minute < 30):
            return "15m"
        # 10:30-14:30: Use 30m for confirmed trends
        else:
            return "30m"

    def fetch_data(self, symbol: str, timeframe: str) -> Optional[pd.DataFrame]:
        """Fetch OHLCV data with specified timeframe"""
        try:
            import yfinance as yf

            # Map timeframe to yfinance interval
            interval_map = {"15m": "15m", "30m": "30m"}
            interval = interval_map.get(timeframe, "15m")

            data = yf.download(symbol, period='1d', interval=interval, progress=False)

            if len(data) < 20:
                return None

            # Add typical price for VWAP
            data['Typical_Price'] = (data['High'] + data['Low'] + data['Close']) / 3
            data['VWAP'] = (data['Typical_Price'] * data['Volume']).cumsum() / data['Volume'].cumsum()

            return data

        except Exception as e:
            logger.error(f"Error fetching {symbol}: {e}")
            return None

    def calculate_quality_score(self, symbol: str, data: pd.DataFrame, setup_type: str, stage: RRStage) -> Tuple[float, Dict]:
        """Calculate quality score with stage-specific requirements"""
        score = 0
        factors = {}

        if len(data) < 20:
            return 0, {}

        price = data['Close'].iloc[-1]

        # 1. Trend Strength (0-2 points)
        ema_9 = data['Close'].ewm(span=9).mean().iloc[-1]
        ema_21 = data['Close'].ewm(span=21).mean().iloc[-1]
        ema_50 = data['Close'].ewm(span=50).mean().iloc[-1]

        trend_score = 0
        if price > ema_9 > ema_21 > ema_50:
            trend_score = 2
        elif price > ema_9 > ema_21:
            trend_score = 1.5
        elif price > ema_9:
            trend_score = 1
        factors['trend'] = trend_score
        score += trend_score

        # 2. Volume Confirmation (0-2 points)
        vol_avg = data['Volume'].rolling(20).mean().iloc[-1]
        vol_current = data['Volume'].iloc[-1]
        vol_ratio = vol_current / vol_avg if vol_avg > 0 else 0

        vol_score = 0
        if vol_ratio > 2.5:
            vol_score = 2
        elif vol_ratio > 1.8:
            vol_score = 1.5
        elif vol_ratio > 1.2:
            vol_score = 1
        factors['volume'] = vol_score
        score += vol_score

        # 3. Volatility Regime (0-2 points) - Stage dependent
        atr = (data['High'] - data['Low']).rolling(14).mean().iloc[-1]
        atr_pct = (atr / price) * 100

        # For 1:5, need higher volatility; for 1:1, lower is OK
        if stage == RRStage.RR_1_5:
            vol_regime_score = 2 if 1.0 <= atr_pct <= 2.5 else (1 if 0.7 <= atr_pct <= 3.0 else 0)
        elif stage == RRStage.RR_1_2:
            vol_regime_score = 2 if 0.7 <= atr_pct <= 2.0 else (1 if 0.5 <= atr_pct <= 2.5 else 0)
        else:  # 1:1
            vol_regime_score = 2 if 0.5 <= atr_pct <= 1.5 else (1 if 0.3 <= atr_pct <= 2.0 else 0)

        factors['volatility'] = vol_regime_score
        score += vol_regime_score

        # 4. Momentum Quality (0-2 points)
        rsi = self._calculate_rsi(data['Close'], 14).iloc[-1]
        macd, signal = self._calculate_macd(data['Close'])

        momentum_score = 0
        if stage == RRStage.RR_1_5:
            # For 1:5, need strong momentum
            if 45 <= rsi <= 65 and macd > signal * 1.2:
                momentum_score = 2
            elif 40 <= rsi <= 70:
                momentum_score = 1
        else:
            # For 1:1/1:2, moderate momentum OK
            if 40 <= rsi <= 60 and macd > signal:
                momentum_score = 2
            elif 35 <= rsi <= 65:
                momentum_score = 1

        factors['momentum'] = momentum_score
        score += momentum_score

        # 5. Setup History (0-1 point)
        setup_score = self._get_setup_quality(symbol, setup_type, stage)
        factors['setup_history'] = setup_score
        score += setup_score

        # 6. Time Quality (0-1 point)
        current_hour = datetime.now().hour
        time_score = 0
        if 10 <= current_hour <= 13:
            time_score = 1
        elif current_hour == 9 or current_hour == 14:
            time_score = 0.5
        factors['time'] = time_score
        score += time_score

        return score, factors

    def _calculate_rsi(self, prices: pd.Series, period: int = 14) -> pd.Series:
        delta = prices.diff()
        gain = (delta.where(delta > 0, 0)).rolling(window=period).mean()
        loss = (-delta.where(delta < 0, 0)).rolling(window=period).mean()
        rs = gain / loss
        return 100 - (100 / (1 + rs))

    def _calculate_macd(self, prices: pd.Series) -> Tuple[float, float]:
        ema_12 = prices.ewm(span=12).mean().iloc[-1]
        ema_26 = prices.ewm(span=26).mean().iloc[-1]
        macd = ema_12 - ema_26
        signal = prices.ewm(span=9).mean().iloc[-1]
        return macd, signal

    def _get_setup_quality(self, symbol: str, setup_type: str, stage: RRStage) -> float:
        """Check historical performance for this setup+stage combo"""
        key = f"{setup_type}_{stage.value}"

        if key not in self.learning['setup_performance']:
            return 0.5

        perf = self.learning['setup_performance'][key]
        if perf['trades'] < 3:
            return 0.5

        win_rate = perf['wins'] / perf['trades']
        if win_rate > 0.6:
            return 1.0
        elif win_rate > 0.45:
            return 0.7
        elif win_rate < 0.3:
            return 0.0
        return 0.5

    def detect_setup(self, symbol: str, data: pd.DataFrame, timeframe: str) -> Optional[str]:
        """Detect setup pattern based on timeframe"""
        if len(data) < 10:
            return None

        price = data['Close'].iloc[-1]
        high = data['High'].iloc[-1]
        low = data['Low'].iloc[-1]
        open_price = data['Open'].iloc[-1]
        vwap = data['VWAP'].iloc[-1]

        current_time = datetime.now().strftime("%H:%M")

        # Setup 1: Opening Range Breakout (ORB) - only on 15m, before 10:30
        if timeframe == "15m" and current_time <= "10:30":
            if len(data) >= 2:
                first_2 = data.iloc[:2]  # First 2 x 15m = 30 min
                orb_high = first_2['High'].max()
                orb_low = first_2['Low'].min()

                if price > orb_high * 1.002:
                    return "ORB_BREAKOUT_LONG"
                elif price < orb_low * 0.998:
                    return "ORB_BREAKOUT_SHORT"

        # Setup 2: VWAP Pullback - both timeframes
        if abs(price - vwap) / price < 0.008:
            if price > vwap and data['Close'].iloc[-2] > data['Open'].iloc[-2]:
                return "VWAP_PULLBACK_LONG"
            elif price < vwap and data['Close'].iloc[-2] < data['Open'].iloc[-2]:
                return "VWAP_PULLBACK_SHORT"

        # Setup 3: Trend Continuation - 30m preferred
        if len(data) >= 3:
            last_3 = data.iloc[-3:]
            if timeframe == "30m":
                # Stronger confirmation on 30m
                if all(last_3['Close'] > last_3['Open']) and all(last_3['Close'] > last_3['Close'].shift(1)):
                    return "TREND_CONTINUATION_LONG"
                elif all(last_3['Close'] < last_3['Open']) and all(last_3['Close'] < last_3['Close'].shift(1)):
                    return "TREND_CONTINUATION_SHORT"
            else:  # 15m
                if all(last_3['Close'] > last_3['Open']):
                    return "TREND_CONTINUATION_LONG"
                elif all(last_3['Close'] < last_3['Open']):
                    return "TREND_CONTINUATION_SHORT"

        # Setup 4: Range Expansion - both timeframes
        recent_range = (data['High'] - data['Low']).iloc[-5:].mean()
        current_range = high - low

        if current_range > recent_range * 1.3:
            if price > open_price:
                return "RANGE_EXPANSION_LONG"
            else:
                return "RANGE_EXPANSION_SHORT"

        return None

    def determine_stage(self, quality_score: float, setup_type: str, data: pd.DataFrame) -> Optional[RRStage]:
        """Determine which RR stage this signal qualifies for"""
        price = data['Close'].iloc[-1]
        atr = (data['High'] - data['Low']).rolling(14).mean().iloc[-1]
        atr_pct = (atr / price) * 100

        # Check 1:5 first (highest quality)
        required_score_5 = self.min_quality_base + (self.min_quality_step * 2)
        if quality_score >= required_score_5:
            # Additional check: need sufficient volatility for 1:5
            if atr_pct >= 0.8:
                return RRStage.RR_1_5

        # Check 1:2
        required_score_2 = self.min_quality_base + self.min_quality_step
        if quality_score >= required_score_2:
            return RRStage.RR_1_2

        # Check 1:1 (base)
        if quality_score >= self.min_quality_base:
            return RRStage.RR_1_1

        return None

    def generate_signal(self, symbol: str, data: pd.DataFrame, timeframe: str) -> Optional[Signal]:
        """Generate signal with progressive RR targets"""
        setup_type = self.detect_setup(symbol, data, timeframe)
        if not setup_type:
            return None

        # Try stages from highest to lowest
        for stage in [RRStage.RR_1_5, RRStage.RR_1_2, RRStage.RR_1_1]:
            score, factors = self.calculate_quality_score(symbol, data, setup_type, stage)

            # Check if quality meets this stage's requirement
            required = self.min_quality_base + (self.min_quality_step * (self.rr_stages.index(stage.value)))

            if score < required:
                continue

            # Generate signal for this stage
            price = data['Close'].iloc[-1]
            atr = (data['High'] - data['Low']).rolling(14).mean().iloc[-1]

            # Dynamic stop based on stage
            if stage == RRStage.RR_1_5:
                stop_pct = max(0.6, min(1.2, (atr / price) * 100))
            elif stage == RRStage.RR_1_2:
                stop_pct = max(0.5, min(1.0, (atr / price) * 100))
            else:  # 1:1
                stop_pct = max(0.4, min(0.8, (atr / price) * 100))

            stop_distance = price * (stop_pct / 100)

            # Calculate all three targets
            target_1_1 = price + stop_distance * 1.0 if "LONG" in setup_type else price - stop_distance * 1.0
            target_1_2 = price + stop_distance * 2.0 if "LONG" in setup_type else price - stop_distance * 2.0
            target_1_5 = price + stop_distance * 5.0 if "LONG" in setup_type else price - stop_distance * 5.0

            direction = "LONG" if "LONG" in setup_type else "SHORT"

            if direction == "LONG":
                sl = price - stop_distance
            else:
                sl = price + stop_distance

            # Position sizing
            qty = int(self.risk_amount / stop_distance)
            max_qty = int((self.capital * 5) / price)
            qty = min(qty, max_qty)

            if qty < 1:
                return None

            return Signal(
                symbol=symbol,
                direction=direction,
                entry=round(price, 2),
                sl=round(sl, 2),
                targets=[round(target_1_1, 2), round(target_1_2, 2), round(target_1_5, 2)],
                qty=qty,
                quality_score=score,
                setup_type=setup_type,
                timeframe=timeframe,
                stage=stage,
                factors=factors,
                timestamp=datetime.now().isoformat()
            )

        return None

    def run_once(self):
        """Single scan cycle"""
        logger.info(f"Scanner V5R-Pro v{self.version} - Progressive RR Ladder")
        logger.info(f"Session: {self.scan_start} - {self.scan_end} IST")

        now = datetime.now()
        current_time = now.strftime("%H:%M")

        if current_time < self.scan_start or current_time > self.scan_end:
            logger.info(f"Outside session window ({current_time})")
            return

        # Select timeframe based on time of day
        timeframe = self.get_timeframe_for_hour()
        logger.info(f"Using timeframe: {timeframe}")

        universe_file = 'universe_fno.txt'
        if not os.path.exists(universe_file):
            logger.error(f"Universe file not found: {universe_file}")
            return

        with open(universe_file, 'r') as f:
            symbols = [line.strip() for line in f if line.strip() and not line.startswith('#')]

        signals_generated = 0

        for symbol in symbols:
            data = self.fetch_data(symbol, timeframe)
            if data is None:
                continue

            signal = self.generate_signal(symbol, data, timeframe)
            if signal:
                self._record_signal(signal)
                signals_generated += 1
                logger.info(
                    f"SIGNAL: {signal.symbol} {signal.direction} @ {signal.entry} | "
                    f"Stage: {signal.stage.value} | Score: {signal.quality_score}/10 | "
                    f"Setup: {signal.setup_type} | TF: {signal.timeframe}"
                )

        logger.info(f"Cycle complete. Signals: {signals_generated}")
        self._update_daily_summary()

    def _record_signal(self, signal: Signal):
        """Record signal to journal"""
        trade_id = f"V5RP_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{signal.symbol}"

        new_row = {
            'TradeID': trade_id,
            'Timestamp': signal.timestamp,
            'Symbol': signal.symbol,
            'Direction': signal.direction,
            'Entry': signal.entry,
            'SL': signal.sl,
            'Target_1_1': signal.targets[0],
            'Target_1_2': signal.targets[1],
            'Target_1_5': signal.targets[2],
            'Qty': signal.qty,
            'Quality_Score': signal.quality_score,
            'Setup_Type': signal.setup_type,
            'Timeframe': signal.timeframe,
            'Stage': signal.stage.value,
            'Status': 'OPEN',
            'DayOfWeek': datetime.now().strftime('%A'),
            'Hour': datetime.now().hour,
            'Factors': json.dumps(signal.factors)
        }

        df = pd.read_csv(self.trade_journal)
        df = pd.concat([df, pd.DataFrame([new_row])], ignore_index=True)
        df.to_csv(self.trade_journal, index=False)

        if self.config.get('telegram_token'):
            self._send_telegram_alert(signal, trade_id)

    def _send_telegram_alert(self, signal: Signal, trade_id: str):
        """Send Telegram notification"""
        try:
            import requests

            # Build message based on stage
            if signal.stage == RRStage.RR_1_5:
                stage_msg = "STAGE 3: 1:5 RR (Aggressive)"
                target_msg = f"T1(1:1): {signal.targets[0]} | T2(1:2): {signal.targets[1]} | T3(1:5): {signal.targets[2]}"
            elif signal.stage == RRStage.RR_1_2:
                stage_msg = "STAGE 2: 1:2 RR (Moderate)"
                target_msg = f"T1(1:1): {signal.targets[0]} | T2(1:2): {signal.targets[1]}"
            else:
                stage_msg = "STAGE 1: 1:1 RR (Conservative)"
                target_msg = f"T1(1:1): {signal.targets[0]}"

            message = f"V5R-PRO SIGNAL - {stage_msg}\n"
            message += "==================\n"
            message += f"Quality: {signal.quality_score}/10\n"
            message += f"Setup: {signal.setup_type}\n"
            message += f"Timeframe: {signal.timeframe}\n"
            message += f"Symbol: {signal.symbol}\n"
            message += f"Direction: {signal.direction}\n"
            message += f"Entry: Rs.{signal.entry}\n"
            message += f"Stop: Rs.{signal.sl}\n"
            message += f"Targets: {target_msg}\n"
            message += f"Qty: {signal.qty}\n"
            message += f"ID: {trade_id}\n"
            message += "=================="

            url = f"https://api.telegram.org/bot{self.config['telegram_token']}/sendMessage"
            payload = {
                'chat_id': self.config['telegram_chat'],
                'text': message,
                'parse_mode': 'HTML'
            }
            response = requests.post(url, json=payload, timeout=10)

            if response.status_code == 200:
                logger.info(f"Telegram alert sent: {signal.symbol}")
            else:
                logger.error(f"Telegram error: {response.status_code}")

        except Exception as e:
            logger.error(f"Telegram error: {e}")

    def _update_daily_summary(self):
        """Update daily statistics"""
        if not os.path.exists(self.trade_journal):
            return

        df = pd.read_csv(self.trade_journal)
        today = datetime.now().date()
        df['Date'] = pd.to_datetime(df['Timestamp']).dt.date
        today_df = df[df['Date'] == today]

        if len(today_df) == 0:
            return

        closed = today_df[today_df['Status'] == 'CLOSED']

        # Count wins by stage
        stage_1_1_wins = len(closed[(closed['Stage'] == '1:1') & (closed['PnL_R'] > 0)])
        stage_1_2_wins = len(closed[(closed['Stage'] == '1:2') & (closed['PnL_R'] > 0)])
        stage_1_5_wins = len(closed[(closed['Stage'] == '1:5') & (closed['PnL_R'] > 0)])

        summary = {
            'Date': str(today),
            'Trades_Taken': len(today_df),
            'Stage_1_1_Wins': stage_1_1_wins,
            'Stage_1_2_Wins': stage_1_2_wins,
            'Stage_1_5_Wins': stage_1_5_wins,
            'Win_Rate': len(closed[closed['PnL_R'] > 0]) / len(closed) if len(closed) > 0 else 0,
            'Net_R': closed['PnL_R'].sum() if len(closed) > 0 else 0,
            'Net_Rs': closed['PnL_Rs'].sum() if len(closed) > 0 else 0,
            'Avg_Quality': today_df['Quality_Score'].mean(),
            'Best_Setup': today_df['Setup_Type'].mode().iloc[0] if len(today_df) > 0 else "None",
            'Verdict': 'SUCCESS' if (len(closed) > 0 and closed['PnL_R'].sum() > 0) else 'PENDING'
        }

        summary_df = pd.read_csv(self.daily_summary)
        summary_df = summary_df[summary_df['Date'] != str(today)]
        summary_df = pd.concat([summary_df, pd.DataFrame([summary])], ignore_index=True)
        summary_df.to_csv(self.daily_summary, index=False)


if __name__ == "__main__":
    scanner = ScannerV5RPro()
    if "--once" in sys.argv:
        scanner.run_once()
    elif "--loop" in sys.argv:
        while True:
            now = datetime.now()
            if now.strftime("%H:%M") > scanner.scan_end:
                break
            scanner.run_once()
            time.sleep(900)  # 15 minutes
    else:
        print("Usage: python scanner_v5r_pro.py [--once|--loop]")
