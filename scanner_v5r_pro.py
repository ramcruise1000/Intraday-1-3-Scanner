#!/usr/bin/env python3
"""
Scanner V5R-Pro v5.3.1 - WITH TELEGRAM STATUS MESSAGES
- Sends summary after every run
- IST timezone conversion
- Relaxed quality thresholds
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
        self.version = "5.3.1"
        self.config = self._load_config()
        self.journal_path = "journal_v5r_pro/"
        self.trade_journal = f"{self.journal_path}trade_journal_v5r_pro.csv"
        self.daily_summary = f"{self.journal_path}daily_summary_v5r_pro.csv"
        self.learning_state = f"{self.journal_path}learning_state_v5r_pro.json"

        self.scan_start = "09:30"
        self.scan_end = "14:30"

        self.capital = self.config.get('capital', 20000)
        self.risk_amount = self.config.get('risk_amount', 70)
        self.max_active_signals = self.config.get('max_active_signals', 10)
        self.rr = 5.0
        self.lookback_days = 10

        self.rr_stages = [1.0, 2.0, 5.0]
        self.min_quality_base = 5.0
        self.min_quality_step = 0.5

        # Stats tracking for summary
        self.stats = {
            'symbols_scanned': 0,
            'data_fetch_success': 0,
            'data_fetch_failed': 0,
            'setups_detected': 0,
            'quality_passed': 0,
            'signals_generated': 0,
            'errors': []
        }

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
        utc_now = datetime.utcnow()
        ist_offset = timedelta(hours=5, minutes=30)
        return utc_now + ist_offset

    def get_ist_time_str(self) -> str:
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
            return False
        return True

    def get_timeframe_for_hour(self) -> str:
        ist_hour = self.get_ist_time().hour
        ist_minute = self.get_ist_time().minute
        if ist_hour == 9 or (ist_hour == 10 and ist_minute < 30):
            return "15m"
        else:
            return "30m"

    def fetch_data(self, symbol: str, timeframe: str) -> Optional[pd.DataFrame]:
        try:
            import yfinance as yf

            interval_map = {"15m": "15m", "30m": "30m"}
            interval = interval_map.get(timeframe, "15m")

            data = yf.download(symbol, period='1d', interval=interval, progress=False)

            if data is None or len(data) < 5:
                self.stats['data_fetch_failed'] += 1
                return None

            data['Typical_Price'] = (data['High'] + data['Low'] + data['Close']) / 3
            data['VWAP'] = (data['Typical_Price'] * data['Volume']).cumsum() / data['Volume'].cumsum()

            self.stats['data_fetch_success'] += 1
            return data

        except Exception as e:
            self.stats['data_fetch_failed'] += 1
            self.stats['errors'].append(f"{symbol}: {str(e)[:50]}")
            return None

    def calculate_quality_score(self, symbol: str, data: pd.DataFrame, setup_type: str, stage: RRStage) -> Tuple[float, Dict]:
        score = 0
        factors = {}

        if len(data) < 5:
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

        # 2. Volume Confirmation (0-2 points)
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

        # 3. Volatility Regime (0-2 points)
        atr = (data['High'] - data['Low']).rolling(10).mean().iloc[-1]
        atr_pct = (atr / price) * 100

        vol_regime_score = 0
        if 0.3 <= atr_pct <= 3.0:
            vol_regime_score = 2
        elif 0.2 <= atr_pct <= 4.0:
            vol_regime_score = 1
        factors['volatility'] = vol_regime_score
        score += vol_regime_score

        # 4. Momentum Quality (0-2 points)
        rsi = self._calculate_rsi(data['Close'], 14).iloc[-1]

        momentum_score = 0
        if 35 <= rsi <= 70:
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
        if len(data) < 3:
            return None

        price = data['Close'].iloc[-1]
        high = data['High'].iloc[-1]
        low = data['Low'].iloc[-1]
        open_price = data['Open'].iloc[-1]

        if 'VWAP' not in data.columns:
            data['Typical_Price'] = (data['High'] + data['Low'] + data['Close']) / 3
            data['VWAP'] = (data['Typical_Price'] * data['Volume']).cumsum() / data['Volume'].cumsum()

        vwap = data['VWAP'].iloc[-1]
        ist_hour = self.get_ist_time().hour

        # Setup 1: ORB Breakout
        if timeframe == "15m" and ist_hour < 11:
            if len(data) >= 2:
                first_2 = data.iloc[:2]
                orb_high = first_2['High'].max()
                orb_low = first_2['Low'].min()

                if price > orb_high * 1.001:
                    return "ORB_BREAKOUT_LONG"
                elif price < orb_low * 0.999:
                    return "ORB_BREAKOUT_SHORT"

        # Setup 2: VWAP Pullback
        vwap_diff_pct = abs(price - vwap) / price * 100
        if vwap_diff_pct < 2.0:
            if price > vwap and data['Close'].iloc[-1] > data['Open'].iloc[-1]:
                return "VWAP_PULLBACK_LONG"
            elif price < vwap and data['Close'].iloc[-1] < data['Open'].iloc[-1]:
                return "VWAP_PULLBACK_SHORT"

        # Setup 3: Trend Continuation
        if len(data) >= 2:
            last_2 = data.iloc[-2:]
            if all(last_2['Close'] > last_2['Open']):
                return "TREND_CONTINUATION_LONG"
            elif all(last_2['Close'] < last_2['Open']):
                return "TREND_CONTINUATION_SHORT"

        # Setup 4: Range Expansion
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
        required_5 = self.min_quality_base + (self.min_quality_step * 2)
        if quality_score >= required_5:
            return RRStage.RR_1_5

        required_2 = self.min_quality_base + self.min_quality_step
        if quality_score >= required_2:
            return RRStage.RR_1_2

        if quality_score >= self.min_quality_base:
            return RRStage.RR_1_1

        return None

    def generate_signal(self, symbol: str, data: pd.DataFrame, timeframe: str) -> Optional[Signal]:
        setup_type = self.detect_setup(symbol, data, timeframe)
        if not setup_type:
            return None

        self.stats['setups_detected'] += 1

        for stage in [RRStage.RR_1_5, RRStage.RR_1_2, RRStage.RR_1_1]:
            score, factors = self.calculate_quality_score(symbol, data, setup_type, stage)
            required = self.min_quality_base + (self.min_quality_step * (self.rr_stages.index(stage.value)))

            if score < required:
                continue

            self.stats['quality_passed'] += 1

            price = data['Close'].iloc[-1]
            atr = (data['High'] - data['Low']).rolling(10).mean().iloc[-1]

            if stage == RRStage.RR_1_5:
                stop_pct = max(0.5, min(1.5, (atr / price) * 100))
            elif stage == RRStage.RR_1_2:
                stop_pct = max(0.4, min(1.2, (atr / price) * 100))
            else:
                stop_pct = max(0.3, min(1.0, (atr / price) * 100))

            stop_distance = price * (stop_pct / 100)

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
                timestamp=self.get_ist_time().isoformat()
            )

        return None

    def send_telegram_message(self, message: str) -> bool:
        """Send Telegram message"""
        if not self.config.get('telegram_token') or not self.config.get('telegram_chat'):
            logger.warning("Telegram not configured")
            return False

        try:
            import requests
            url = f"https://api.telegram.org/bot{self.config['telegram_token']}/sendMessage"
            payload = {
                'chat_id': self.config['telegram_chat'],
                'text': message,
                'parse_mode': 'HTML'
            }
            response = requests.post(url, json=payload, timeout=10)

            if response.status_code == 200:
                return True
            else:
                logger.error(f"Telegram error: {response.status_code}")
                return False

        except Exception as e:
            logger.error(f"Telegram error: {e}")
            return False

    def send_status_summary(self):
        """Send status summary to Telegram after every run"""
        ist_time = self.get_ist_time()
        ist_str = ist_time.strftime("%H:%M IST")
        date_str = ist_time.strftime("%d %b %Y")

        active_count = self.get_active_signal_count()

        # Build summary message
        message = f"<b>📊 V5R-PRO STATUS</b>\n"
        message += f"━━━━━━━━━━━━━━━\n"
        message += f"🕐 {ist_str} | {date_str}\n"
        message += f"━━━━━━━━━━━━━━━\n\n"

        # Session status
        if ist_str < self.scan_start:
            message += f"⏰ <b>Status:</b> Waiting for market open\n"
            message += f"   Session starts at {self.scan_start} IST\n\n"
        elif ist_str > self.scan_end:
            message += f"🔴 <b>Status:</b> Market closed\n"
            message += f"   Session ended at {self.scan_end} IST\n\n"
        else:
            message += f"🟢 <b>Status:</b> Market OPEN\n"
            message += f"   Timeframe: {self.get_timeframe_for_hour()}\n\n"

        # Stats
        message += f"<b>📈 Scan Results:</b>\n"
        message += f"   Symbols scanned: {self.stats['symbols_scanned']}\n"
        message += f"   Data success: {self.stats['data_fetch_success']}\n"
        message += f"   Data failed: {self.stats['data_fetch_failed']}\n"
        message += f"   Setups found: {self.stats['setups_detected']}\n"
        message += f"   Quality passed: {self.stats['quality_passed']}\n\n"

        # Signals
        message += f"<b>🎯 Signals:</b>\n"
        message += f"   New signals: {self.stats['signals_generated']}\n"
        message += f"   Active: {active_count}/{self.max_active_signals}\n"

        if active_count >= self.max_active_signals:
            message += f"   ⚠️ MAX REACHED - Study mode\n"

        message += f"\n"

        # Recent signals from journal
        if os.path.exists(self.trade_journal):
            df = pd.read_csv(self.trade_journal)
            today = ist_time.date()
            df['Date'] = pd.to_datetime(df['Timestamp']).dt.date
            today_signals = df[df['Date'] == today]

            if len(today_signals) > 0:
                message += f"<b>📋 Today's Signals ({len(today_signals)}):</b>\n"
                for _, row in today_signals.tail(3).iterrows():
                    status_emoji = "🟢" if row['Status'] == 'OPEN' else "✅" if row.get('PnL_R', 0) > 0 else "🔴"
                    message += f"   {status_emoji} {row['Symbol']} {row['Direction']} ({row['Stage']})\n"

                if len(today_signals) > 3:
                    message += f"   ... and {len(today_signals) - 3} more\n"

        # Errors if any
        if self.stats['errors']:
            message += f"\n⚠️ <b>Errors ({len(self.stats['errors'])}):</b>\n"
            for err in self.stats['errors'][:3]:
                message += f"   • {err}\n"

        message += f"\n━━━━━━━━━━━━━━━\n"
        message += f"<i>Scanner v{self.version}</i>"

        # Send message
        success = self.send_telegram_message(message)
        if success:
            logger.info("📱 Status summary sent to Telegram")
        else:
            logger.warning("Failed to send Telegram status")

    def run_once(self):
        """Single scan cycle with status summary"""
        ist_now = self.get_ist_time()
        ist_time_str = self.get_ist_time_str()

        logger.info(f"=" * 60)
        logger.info(f"Scanner V5R-Pro v{self.version}")
        logger.info(f"IST: {ist_time_str} | UTC: {datetime.utcnow().strftime('%H:%M')}")
        logger.info(f"Session: {self.scan_start} - {self.scan_end} IST")
        logger.info(f"=" * 60)

        # Reset stats
        self.stats = {
            'symbols_scanned': 0,
            'data_fetch_success': 0,
            'data_fetch_failed': 0,
            'setups_detected': 0,
            'quality_passed': 0,
            'signals_generated': 0,
            'errors': []
        }

        # Check if market is open
        market_open = self.scan_start <= ist_time_str <= self.scan_end

        if not market_open:
            logger.info(f"Market closed (IST: {ist_time_str})")
            self.send_status_summary()
            return

        # Check signal limit
        active_count = self.get_active_signal_count()
        if active_count >= self.max_active_signals:
            logger.info(f"Max signals reached ({active_count}/{self.max_active_signals})")
            self._study_for_accuracy()
            self.send_status_summary()
            return

        timeframe = self.get_timeframe_for_hour()
        logger.info(f"Timeframe: {timeframe} | Active: {active_count}/{self.max_active_signals}")

        # Load universe
        universe_file = 'universe_fno.txt'
        if not os.path.exists(universe_file):
            logger.error(f"Universe file not found: {universe_file}")
            self.stats['errors'].append("Universe file missing")
            self.send_status_summary()
            return

        with open(universe_file, 'r') as f:
            symbols = [line.strip() for line in f if line.strip() and not line.startswith('#')]

        self.stats['symbols_scanned'] = len(symbols)
        logger.info(f"Scanning {len(symbols)} symbols...")

        # Scan symbols
        for symbol in symbols:
            if not self.can_generate_signal():
                break

            data = self.fetch_data(symbol, timeframe)
            if data is None:
                continue

            signal = self.generate_signal(symbol, data, timeframe)
            if signal:
                self._record_signal(signal)
                self.stats['signals_generated'] += 1
                logger.info(f"✅ SIGNAL: {signal.symbol} {signal.direction} @ {signal.entry}")

        # Update summary
        self._update_daily_summary()

        # Send status to Telegram
        self.send_status_summary()

        logger.info(f"=" * 60)
        logger.info(f"SCAN COMPLETE: {self.stats['signals_generated']} new signals")
        logger.info(f"=" * 60)

    def _study_for_accuracy(self):
        """Study closed trades"""
        if not os.path.exists(self.trade_journal):
            return

        df = pd.read_csv(self.trade_journal)
        closed = df[df['Status'] == 'CLOSED']

        if len(closed) < 3:
            return

        logger.info("STUDY MODE - Analyzing closed trades")

        for stage in ['1:1', '1:2', '1:5']:
            stage_trades = closed[closed['Stage'] == stage]
            if len(stage_trades) > 0:
                win_rate = len(stage_trades[stage_trades['PnL_R'] > 0]) / len(stage_trades)
                logger.info(f"  {stage}: {len(stage_trades)} trades | Win: {win_rate:.1%}")

        self._save_learning_state()

    def _record_signal(self, signal: Signal):
        """Record signal"""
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

        # Send individual signal alert
        self._send_signal_alert(signal, trade_id, self.get_active_signal_count())

    def _send_signal_alert(self, signal: Signal, trade_id: str, active_count: int):
        """Send individual signal alert"""
        if signal.stage == RRStage.RR_1_5:
            stage_msg = "STAGE 3: 1:5 RR"
            target_msg = f"T1: {signal.targets[0]} | T2: {signal.targets[1]} | T3: {signal.targets[2]}"
        elif signal.stage == RRStage.RR_1_2:
            stage_msg = "STAGE 2: 1:2 RR"
            target_msg = f"T1: {signal.targets[0]} | T2: {signal.targets[1]}"
        else:
            stage_msg = "STAGE 1: 1:1 RR"
            target_msg = f"T1: {signal.targets[0]}"

        message = f"🎯 <b>V5R-PRO SIGNAL ({active_count}/10)</b>\n"
        message += f"━━━━━━━━━━━━━━━\n"
        message += f"{stage_msg}\n"
        message += f"Quality: {signal.quality_score}/10\n"
        message += f"Setup: {signal.setup_type}\n"
        message += f"Symbol: {signal.symbol}\n"
        message += f"Direction: {signal.direction}\n"
        message += f"Entry: Rs.{signal.entry}\n"
        message += f"Stop: Rs.{signal.sl}\n"
        message += f"Targets: {target_msg}\n"
        message += f"Risk: Rs.70 | Qty: {signal.qty}\n"
        message += f"━━━━━━━━━━━━━━━"

        self.send_telegram_message(message)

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
