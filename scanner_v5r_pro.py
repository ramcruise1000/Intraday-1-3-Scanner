#!/usr/bin/env python3
"""
Scanner V5R-Pro v5.3.0 - FIXED VERSION
- IST timezone conversion
- Better error logging
- Relaxed quality thresholds
- More setup detection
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
    RR_1_1 = "1:1"
    RR_1_2 = "1:2"
    RR_1_5 = "1:5"


@dataclass
class Signal:
    symbol: str
    direction: str
    entry: float
    sl: float
    targets: List[float]
    qty: int
    quality_score: float
    setup_type: str
    timeframe: str
    stage: RRStage
    factors: Dict
    timestamp: str


class ScannerV5RPro:
    def __init__(self):
        self.version = "5.3.0"
        self.config = self._load_config()
        self.journal_path = "journal_v5r_pro/"
        self.trade_journal = f"{self.journal_path}trade_journal_v5r_pro.csv"
        self.daily_summary = f"{self.journal_path}daily_summary_v5r_pro.csv"
        self.learning_state = f"{self.journal_path}learning_state_v5r_pro.json"

        # Session times (IST)
        self.scan_start = "09:30"
        self.scan_end = "14:30"

        # Config values
        self.capital = self.config.get('capital', 20000)
        self.risk_amount = self.config.get('risk_amount', 70)
        self.max_active_signals = self.config.get('max_active_signals', 10)
        self.rr = 5.0
        self.lookback_days = 10

        # RELAXED Progressive RR configuration
        self.rr_stages = [1.0, 2.0, 5.0]
        self.min_quality_base = 5.0  # REDUCED from 6.5
        self.min_quality_step = 0.5

        self._init_journal()
        self._load_learning_state()

    def _load_config(self):
        config = {}
        if os.path.exists('config_v5r_pro.json'):
            with open('config_v5r_pro.json', 'r') as f:
                config = json.load(f)
        config['capital'] = float(os.getenv('SCANNER_V5R_CAPITAL', config.get('capital', 20000)))
        config['risk_amount'] = float(os.getenv('SCANNER_V5R_RISK', config.get('risk_amount', 70)))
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
                'Date', 'Trades_Taken', 'Active_Signals', 'Stage_1_1_Wins', 
                'Stage_1_2_Wins', 'Stage_1_5_Wins', 'Win_Rate', 'Net_R', 'Net_Rs',
                'Avg_Quality', 'Best_Setup', 'Verdict', 'Learning_Applied'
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

    def get_ist_time(self) -> datetime:
        """Get current IST time from UTC"""
        utc_now = datetime.utcnow()
        ist_offset = timedelta(hours=5, minutes=30)
        return utc_now + ist_offset

    def get_ist_time_str(self) -> str:
        """Get IST time as HH:MM string"""
        return self.get_ist_time().strftime("%H:%M")

    def get_active_signal_count(self) -> int:
        if not os.path.exists(self.trade_journal):
            return 0
        df = pd.read_csv(self.trade_journal)
        active = len(df[df['Status'] == 'OPEN'])
        return active

    def can_generate_signal(self) -> bool:
        active_count = self.get_active_signal_count()
        if active_count >= self.max_active_signals:
            logger.info(f"Max active signals reached ({active_count}/{self.max_active_signals})")
            return False
        return True

    def get_timeframe_for_hour(self) -> str:
        """Get timeframe based on IST hour"""
        ist_hour = self.get_ist_time().hour
        ist_minute = self.get_ist_time().minute

        # 9:30-10:30 IST: Use 15m
        if ist_hour == 9 or (ist_hour == 10 and ist_minute < 30):
            return "15m"
        # 10:30-14:30 IST: Use 30m
        else:
            return "30m"

    def fetch_data(self, symbol: str, timeframe: str) -> Optional[pd.DataFrame]:
        """Fetch OHLCV data with error handling"""
        try:
            import yfinance as yf

            interval_map = {"15m": "15m", "30m": "30m"}
            interval = interval_map.get(timeframe, "15m")

            logger.debug(f"Fetching {symbol} with {interval}")
            data = yf.download(symbol, period='1d', interval=interval, progress=False)

            if data is None or len(data) < 10:
                logger.debug(f"Insufficient data for {symbol}: {len(data) if data is not None else 0} bars")
                return None

            # Add indicators
            data['Typical_Price'] = (data['High'] + data['Low'] + data['Close']) / 3
            data['VWAP'] = (data['Typical_Price'] * data['Volume']).cumsum() / data['Volume'].cumsum()

            logger.debug(f"Fetched {len(data)} bars for {symbol}")
            return data

        except Exception as e:
            logger.warning(f"Error fetching {symbol}: {e}")
            return None

    def calculate_quality_score(self, symbol: str, data: pd.DataFrame, setup_type: str, stage: RRStage) -> Tuple[float, Dict]:
        """Calculate quality score - RELAXED VERSION"""
        score = 0
        factors = {}

        if len(data) < 10:
            return 0, {}

        price = data['Close'].iloc[-1]

        # 1. Trend Strength (0-2 points)
        ema_9 = data['Close'].ewm(span=9).mean().iloc[-1]
        ema_21 = data['Close'].ewm(span=21).mean().iloc[-1]

        trend_score = 0
        if price > ema_9 > ema_21:
            trend_score = 2
        elif price > ema_9 or ema_9 > ema_21:
            trend_score = 1
        factors['trend'] = trend_score
        score += trend_score

        # 2. Volume Confirmation (0-2 points) - RELAXED
        vol_avg = data['Volume'].rolling(10).mean().iloc[-1]
        vol_current = data['Volume'].iloc[-1]
        vol_ratio = vol_current / vol_avg if vol_avg > 0 else 0

        vol_score = 0
        if vol_ratio > 1.5:
            vol_score = 2
        elif vol_ratio > 1.0:
            vol_score = 1.5
        elif vol_ratio > 0.8:
            vol_score = 1
        factors['volume'] = vol_score
        score += vol_score

        # 3. Volatility Regime (0-2 points) - RELAXED
        atr = (data['High'] - data['Low']).rolling(10).mean().iloc[-1]
        atr_pct = (atr / price) * 100

        vol_regime_score = 0
        if 0.3 <= atr_pct <= 3.0:  # Wider range
            vol_regime_score = 2
        elif 0.2 <= atr_pct <= 4.0:
            vol_regime_score = 1
        factors['volatility'] = vol_regime_score
        score += vol_regime_score

        # 4. Momentum Quality (0-2 points) - RELAXED
        rsi = self._calculate_rsi(data['Close'], 14).iloc[-1]

        momentum_score = 0
        if 35 <= rsi <= 70:  # Wider range
            momentum_score = 2
        elif 30 <= rsi <= 80:
            momentum_score = 1
        factors['momentum'] = momentum_score
        score += momentum_score

        # 5. Setup History (0-1 point)
        setup_score = self._get_setup_quality(symbol, setup_type, stage)
        factors['setup_history'] = setup_score
        score += setup_score

        # 6. Time Quality (0-1 point)
        ist_hour = self.get_ist_time().hour
        time_score = 0
        if 10 <= ist_hour <= 13:
            time_score = 1
        elif 9 <= ist_hour <= 14:
            time_score = 0.5
        factors['time'] = time_score
        score += time_score

        logger.debug(f"Quality score for {symbol}: {score}/10 (trend={trend_score}, vol={vol_score}, volreg={vol_regime_score}, mom={momentum_score})")

        return score, factors

    def _calculate_rsi(self, prices: pd.Series, period: int = 14) -> pd.Series:
        delta = prices.diff()
        gain = (delta.where(delta > 0, 0)).rolling(window=period).mean()
        loss = (-delta.where(delta < 0, 0)).rolling(window=period).mean()
        rs = gain / loss
        return 100 - (100 / (1 + rs))

    def _get_setup_quality(self, symbol: str, setup_type: str, stage: RRStage) -> float:
        key = f"{setup_type}_{stage.value}"
        if key not in self.learning['setup_performance']:
            return 0.5

        perf = self.learning['setup_performance'][key]
        if perf['trades'] < 3:
            return 0.5

        win_rate = perf['wins'] / perf['trades']
        if win_rate > 0.6:
            return 1.0
        elif win_rate > 0.4:
            return 0.7
        elif win_rate < 0.3:
            return 0.0
        return 0.5

    def detect_setup(self, symbol: str, data: pd.DataFrame, timeframe: str) -> Optional[str]:
        """Detect setup - MORE LENIENT VERSION"""
        if len(data) < 5:
            return None

        price = data['Close'].iloc[-1]
        high = data['High'].iloc[-1]
        low = data['Low'].iloc[-1]
        open_price = data['Open'].iloc[-1]

        # Calculate VWAP if not present
        if 'VWAP' not in data.columns:
            data['Typical_Price'] = (data['High'] + data['Low'] + data['Close']) / 3
            data['VWAP'] = (data['Typical_Price'] * data['Volume']).cumsum() / data['Volume'].cumsum()

        vwap = data['VWAP'].iloc[-1]
        ist_time = self.get_ist_time_str()
        ist_hour = self.get_ist_time().hour

        # Setup 1: ORB Breakout (9:30-10:30 IST, 15m only)
        if timeframe == "15m" and ist_hour < 11:
            if len(data) >= 2:
                first_2 = data.iloc[:2]
                orb_high = first_2['High'].max()
                orb_low = first_2['Low'].min()

                if price > orb_high * 1.001:  # 0.1% break
                    return "ORB_BREAKOUT_LONG"
                elif price < orb_low * 0.999:
                    return "ORB_BREAKOUT_SHORT"

        # Setup 2: VWAP Pullback (MORE LENIENT - 2% instead of 0.8%)
        vwap_diff_pct = abs(price - vwap) / price * 100
        if vwap_diff_pct < 2.0:
            if price > vwap and data['Close'].iloc[-1] > data['Open'].iloc[-1]:
                return "VWAP_PULLBACK_LONG"
            elif price < vwap and data['Close'].iloc[-1] < data['Open'].iloc[-1]:
                return "VWAP_PULLBACK_SHORT"

        # Setup 3: Trend Continuation (2 bars instead of 3)
        if len(data) >= 2:
            last_2 = data.iloc[-2:]
            if all(last_2['Close'] > last_2['Open']):
                return "TREND_CONTINUATION_LONG"
            elif all(last_2['Close'] < last_2['Open']):
                return "TREND_CONTINUATION_SHORT"

        # Setup 4: Range Expansion (1.2x instead of 1.3x)
        if len(data) >= 5:
            recent_range = (data['High'] - data['Low']).iloc[-5:].mean()
            current_range = high - low

            if current_range > recent_range * 1.2:
                if price > open_price:
                    return "RANGE_EXPANSION_LONG"
                else:
                    return "RANGE_EXPANSION_SHORT"

        return None

    def determine_stage(self, quality_score: float, setup_type: str, data: pd.DataFrame) -> Optional[RRStage]:
        """Determine RR stage based on quality"""
        # Try 1:5 first
        required_5 = self.min_quality_base + (self.min_quality_step * 2)
        if quality_score >= required_5:
            return RRStage.RR_1_5

        # Try 1:2
        required_2 = self.min_quality_base + self.min_quality_step
        if quality_score >= required_2:
            return RRStage.RR_1_2

        # Try 1:1
        if quality_score >= self.min_quality_base:
            return RRStage.RR_1_1

        return None

    def generate_signal(self, symbol: str, data: pd.DataFrame, timeframe: str) -> Optional[Signal]:
        """Generate signal with detailed logging"""
        setup_type = self.detect_setup(symbol, data, timeframe)
        if not setup_type:
            logger.debug(f"{symbol}: No setup detected")
            return None

        logger.debug(f"{symbol}: Setup detected - {setup_type}")

        # Calculate quality for highest stage first
        for stage in [RRStage.RR_1_5, RRStage.RR_1_2, RRStage.RR_1_1]:
            score, factors = self.calculate_quality_score(symbol, data, setup_type, stage)
            required = self.min_quality_base + (self.min_quality_step * (self.rr_stages.index(stage.value)))

            logger.debug(f"{symbol}: Stage {stage.value} - Score {score}/10, Required {required}")

            if score < required:
                continue

            # Generate signal
            price = data['Close'].iloc[-1]
            atr = (data['High'] - data['Low']).rolling(10).mean().iloc[-1]

            # Dynamic stop based on stage
            if stage == RRStage.RR_1_5:
                stop_pct = max(0.5, min(1.5, (atr / price) * 100))
            elif stage == RRStage.RR_1_2:
                stop_pct = max(0.4, min(1.2, (atr / price) * 100))
            else:
                stop_pct = max(0.3, min(1.0, (atr / price) * 100))

            stop_distance = price * (stop_pct / 100)

            # Calculate targets
            if "LONG" in setup_type:
                target_1_1 = price + stop_distance * 1.0
                target_1_2 = price + stop_distance * 2.0
                target_1_5 = price + stop_distance * 5.0
                sl = price - stop_distance
            else:
                target_1_1 = price - stop_distance * 1.0
                target_1_2 = price - stop_distance * 2.0
                target_1_5 = price - stop_distance * 5.0
                sl = price + stop_distance

            direction = "LONG" if "LONG" in setup_type else "SHORT"

            # Position sizing with Rs 70 risk
            qty = int(self.risk_amount / stop_distance)
            max_qty = int((self.capital * 5) / price)
            qty = min(qty, max_qty)

            if qty < 1:
                logger.debug(f"{symbol}: Quantity too small ({qty})")
                return None

            logger.info(f"{symbol}: SIGNAL GENERATED - {direction} @ {price}, Stage: {stage.value}, Score: {score}")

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
                timestamp=self.get_ist_time().isoformat()
            )

        logger.debug(f"{symbol}: Quality score too low for all stages")
        return None

    def run_once(self):
        """Single scan cycle with detailed logging"""
        ist_now = self.get_ist_time()
        ist_time_str = self.get_ist_time_str()

        logger.info(f"=" * 60)
        logger.info(f"Scanner V5R-Pro v{self.version}")
        logger.info(f"IST Time: {ist_time_str} | UTC: {datetime.utcnow().strftime('%H:%M')}")
        logger.info(f"Session: {self.scan_start} - {self.scan_end} IST")
        logger.info(f"Risk: Rs.{self.risk_amount} | Max Signals: {self.max_active_signals}")
        logger.info(f"=" * 60)

        # TIME CHECK WITH IST
        if ist_time_str < self.scan_start:
            logger.info(f"⏰ Too early. IST: {ist_time_str}, Session starts: {self.scan_start}")
            return

        if ist_time_str > self.scan_end:
            logger.info(f"⏰ Too late. IST: {ist_time_str}, Session ended: {self.scan_end}")
            return

        # Check signal limit
        active_count = self.get_active_signal_count()
        if active_count >= self.max_active_signals:
            logger.info(f"🛑 Max signals reached ({active_count}/{self.max_active_signals}). Study mode.")
            self._study_for_accuracy()
            return

        timeframe = self.get_timeframe_for_hour()
        logger.info(f"📊 Timeframe: {timeframe} | Active: {active_count}/{self.max_active_signals}")

        # Load universe
        universe_file = 'universe_fno.txt'
        if not os.path.exists(universe_file):
            logger.error(f"❌ Universe file not found: {universe_file}")
            return

        with open(universe_file, 'r') as f:
            symbols = [line.strip() for line in f if line.strip() and not line.startswith('#')]

        logger.info(f"📈 Scanning {len(symbols)} symbols...")

        signals_generated = 0
        setups_found = 0
        quality_passed = 0

        for symbol in symbols:
            if not self.can_generate_signal():
                break

            data = self.fetch_data(symbol, timeframe)
            if data is None:
                continue

            # Check if setup exists
            setup = self.detect_setup(symbol, data, timeframe)
            if setup:
                setups_found += 1

            signal = self.generate_signal(symbol, data, timeframe)
            if signal:
                quality_passed += 1
                self._record_signal(signal)
                signals_generated += 1
                logger.info(
                    f"✅ SIGNAL {self.get_active_signal_count()}/{self.max_active_signals}: "
                    f"{signal.symbol} {signal.direction} @ {signal.entry} | "
                    f"Stage: {signal.stage.value} | Score: {signal.quality_score}/10 | "
                    f"Setup: {signal.setup_type}"
                )

        logger.info(f"=" * 60)
        logger.info(f"📊 SCAN COMPLETE")
        logger.info(f"Symbols scanned: {len(symbols)}")
        logger.info(f"Setups detected: {setups_found}")
        logger.info(f"Quality passed: {quality_passed}")
        logger.info(f"New signals: {signals_generated}")
        logger.info(f"Total active: {self.get_active_signal_count()}/{self.max_active_signals}")
        logger.info(f"=" * 60)

        self._update_daily_summary()

    def _study_for_accuracy(self):
        """Study closed trades"""
        if not os.path.exists(self.trade_journal):
            return

        df = pd.read_csv(self.trade_journal)
        closed = df[df['Status'] == 'CLOSED']

        if len(closed) < 3:
            logger.info("📚 Not enough closed trades for study")
            return

        logger.info("📚 STUDY MODE - Analyzing closed trades...")

        # Analyze by stage
        for stage in ['1:1', '1:2', '1:5']:
            stage_trades = closed[closed['Stage'] == stage]
            if len(stage_trades) > 0:
                win_rate = len(stage_trades[stage_trades['PnL_R'] > 0]) / len(stage_trades)
                avg_r = stage_trades['PnL_R'].mean()
                logger.info(f"  {stage}: {len(stage_trades)} trades | Win: {win_rate:.1%} | Avg R: {avg_r:.2f}")

        # Analyze by setup
        logger.info("  By Setup:")
        for setup in closed['Setup_Type'].unique():
            setup_trades = closed[closed['Setup_Type'] == setup]
            if len(setup_trades) >= 2:
                win_rate = len(setup_trades[setup_trades['PnL_R'] > 0]) / len(setup_trades)
                logger.info(f"    {setup}: {len(setup_trades)} trades | Win: {win_rate:.1%}")

        self._save_learning_state()

    def _record_signal(self, signal: Signal):
        """Record signal to journal"""
        trade_id = f"V5RP_{self.get_ist_time().strftime('%Y%m%d_%H%M%S')}_{signal.symbol}"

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
            'DayOfWeek': self.get_ist_time().strftime('%A'),
            'Hour': self.get_ist_time().hour,
            'Factors': json.dumps(signal.factors)
        }

        df = pd.read_csv(self.trade_journal)
        df = pd.concat([df, pd.DataFrame([new_row])], ignore_index=True)
        df.to_csv(self.trade_journal, index=False)

        if self.config.get('telegram_token'):
            self._send_telegram_alert(signal, trade_id, self.get_active_signal_count())

    def _send_telegram_alert(self, signal: Signal, trade_id: str, active_count: int):
        """Send Telegram alert"""
        try:
            import requests

            if signal.stage == RRStage.RR_1_5:
                stage_msg = "STAGE 3: 1:5 RR"
                target_msg = f"T1: {signal.targets[0]} | T2: {signal.targets[1]} | T3: {signal.targets[2]}"
            elif signal.stage == RRStage.RR_1_2:
                stage_msg = "STAGE 2: 1:2 RR"
                target_msg = f"T1: {signal.targets[0]} | T2: {signal.targets[1]}"
            else:
                stage_msg = "STAGE 1: 1:1 RR"
                target_msg = f"T1: {signal.targets[0]}"

            message = f"V5R-PRO ({active_count}/10)\n"
            message += "==================\n"
            message += f"{stage_msg}\n"
            message += f"Quality: {signal.quality_score}/10\n"
            message += f"Setup: {signal.setup_type}\n"
            message += f"Symbol: {signal.symbol}\n"
            message += f"Direction: {signal.direction}\n"
            message += f"Entry: Rs.{signal.entry}\n"
            message += f"Stop: Rs.{signal.sl}\n"
            message += f"Targets: {target_msg}\n"
            message += f"Risk: Rs.70 | Qty: {signal.qty}\n"
            message += "=================="

            url = f"https://api.telegram.org/bot{self.config['telegram_token']}/sendMessage"
            payload = {
                'chat_id': self.config['telegram_chat'],
                'text': message
            }
            response = requests.post(url, json=payload, timeout=10)

            if response.status_code == 200:
                logger.info(f"📱 Telegram sent: {signal.symbol}")
            else:
                logger.error(f"Telegram error: {response.status_code}")

        except Exception as e:
            logger.error(f"Telegram error: {e}")

    def _update_daily_summary(self):
        """Update daily summary"""
        if not os.path.exists(self.trade_journal):
            return

        df = pd.read_csv(self.trade_journal)
        today = self.get_ist_time().date()
        df['Date'] = pd.to_datetime(df['Timestamp']).dt.date
        today_df = df[df['Date'] == today]

        if len(today_df) == 0:
            return

        closed = today_df[today_df['Status'] == 'CLOSED']
        active = today_df[today_df['Status'] == 'OPEN']

        stage_1_1_wins = len(closed[(closed['Stage'] == '1:1') & (closed['PnL_R'] > 0)])
        stage_1_2_wins = len(closed[(closed['Stage'] == '1:2') & (closed['PnL_R'] > 0)])
        stage_1_5_wins = len(closed[(closed['Stage'] == '1:5') & (closed['PnL_R'] > 0)])

        summary = {
            'Date': str(today),
            'Trades_Taken': len(today_df),
            'Active_Signals': len(active),
            'Stage_1_1_Wins': stage_1_1_wins,
            'Stage_1_2_Wins': stage_1_2_wins,
            'Stage_1_5_Wins': stage_1_5_wins,
            'Win_Rate': len(closed[closed['PnL_R'] > 0]) / len(closed) if len(closed) > 0 else 0,
            'Net_R': closed['PnL_R'].sum() if len(closed) > 0 else 0,
            'Net_Rs': closed['PnL_Rs'].sum() if len(closed) > 0 else 0,
            'Avg_Quality': today_df['Quality_Score'].mean(),
            'Best_Setup': today_df['Setup_Type'].mode().iloc[0] if len(today_df) > 0 else "None",
            'Verdict': 'SUCCESS' if (len(closed) > 0 and closed['PnL_R'].sum() > 0) else 'PENDING',
            'Learning_Applied': self.learning['last_updated'] or 'None'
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
            ist_time = scanner.get_ist_time_str()
            if ist_time > scanner.scan_end:
                break
            scanner.run_once()
            time.sleep(900)
    else:
        print("Usage: python scanner_v5r_pro.py [--once|--loop]")
