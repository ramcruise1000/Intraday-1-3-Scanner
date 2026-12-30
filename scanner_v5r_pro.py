#!/usr/bin/env python3
"""
Scanner V5R-Pro v5.4.0 - COMPLETE VERSION
- Universe file fallback (built-in symbols if missing)
- Winner/Loser pattern separation
- Live signals for winners, Study mode for losers
- Auto-improvement based on 10-day performance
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


class SignalMode(Enum):
    LIVE = "LIVE"      # Winning pattern - trade it
    STUDY = "STUDY"    # Losing pattern - analyze only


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
    mode: SignalMode
    win_rate: float
    factors: Dict
    timestamp: str


class ScannerV5RPro:
    def __init__(self):
        self.version = "5.4.0"
        self.config = self._load_config()
        self.journal_path = "journal_v5r_pro/"
        self.trade_journal = f"{self.journal_path}trade_journal_v5r_pro.csv"
        self.study_journal = f"{self.journal_path}study_journal_v5r_pro.csv"
        self.daily_summary = f"{self.journal_path}daily_summary_v5r_pro.csv"
        self.learning_state = f"{self.journal_path}learning_state_v5r_pro.json"

        self.scan_start = "09:30"
        self.scan_end = "14:30"

        self.capital = self.config.get('capital', 20000)
        self.risk_amount = self.config.get('risk_amount', 70)
        self.max_active_signals = self.config.get('max_active_signals', 10)
        self.rr = 5.0
        self.lookback_days = 10

        # Quality thresholds by pattern type
        self.quality_thresholds = {
            'WINNER': 5.0,   # Easy to fire
            'NEUTRAL': 6.0,  # Standard
            'LOSER': 7.5     # Hard to fire (study only)
        }

        # Built-in fallback universe (top 50 liquid NSE stocks)
        self.fallback_universe = [
            "RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "ICICIBANK.NS", "INFY.NS",
            "HINDUNILVR.NS", "ITC.NS", "SBIN.NS", "BHARTIARTL.NS", "KOTAKBANK.NS",
            "LT.NS", "AXISBANK.NS", "ASIANPAINT.NS", "MARUTI.NS", "SUNPHARMA.NS",
            "TITAN.NS", "ULTRACEMCO.NS", "BAJFINANCE.NS", "WIPRO.NS", "NESTLEIND.NS",
            "ADANIENT.NS", "ADANIPORTS.NS", "APOLLOHOSP.NS", "BAJAJAUTO.NS", "BAJAJFINSV.NS",
            "BPCL.NS", "BRITANNIA.NS", "CIPLA.NS", "COALINDIA.NS", "DIVISLAB.NS",
            "DRREDDY.NS", "EICHERMOT.NS", "GRASIM.NS", "HCLTECH.NS", "HDFCLIFE.NS",
            "HEROMOTOCO.NS", "HINDALCO.NS", "INDUSINDBK.NS", "JSWSTEEL.NS", "M&M.NS",
            "NTPC.NS", "ONGC.NS", "POWERGRID.NS", "SBILIFE.NS", "SHRIRAMFIN.NS",
            "TATAMOTORS.NS", "TATASTEEL.NS", "TECHM.NS", "UPL.NS", "VEDL.NS"
        ]

        self.stats = {
            'symbols_scanned': 0,
            'data_fetch_success': 0,
            'data_fetch_failed': 0,
            'setups_detected': 0,
            'winners_found': 0,
            'losers_found': 0,
            'neutral_found': 0,
            'live_signals': 0,
            'study_signals': 0,
            'errors': []
        }

        self._init_journals()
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

    def _init_journals(self):
        os.makedirs(self.journal_path, exist_ok=True)

        # Live trade journal
        if not os.path.exists(self.trade_journal):
            pd.DataFrame(columns=[
                'TradeID', 'Timestamp', 'Symbol', 'Direction', 'Entry', 'SL',
                'Target_1_1', 'Target_1_2', 'Target_1_5', 'Qty', 'Quality_Score',
                'Setup_Type', 'Timeframe', 'Stage', 'Mode', 'Win_Rate', 'Status',
                'Exit_Price', 'Exit_Stage', 'PnL_R', 'PnL_Rs', 'Exit_Reason',
                'DayOfWeek', 'Hour', 'Factors'
            ]).to_csv(self.trade_journal, index=False)

        # Study journal (for losing patterns)
        if not os.path.exists(self.study_journal):
            pd.DataFrame(columns=[
                'StudyID', 'Timestamp', 'Symbol', 'Direction', 'Entry', 'SL',
                'Target_1_1', 'Target_1_2', 'Target_1_5', 'Qty', 'Quality_Score',
                'Setup_Type', 'Timeframe', 'Stage', 'Mode', 'Win_Rate', 'Status',
                'Exit_Price', 'Exit_Stage', 'PnL_R', 'PnL_Rs', 'Exit_Reason',
                'DayOfWeek', 'Hour', 'Factors', 'Study_Notes'
            ]).to_csv(self.study_journal, index=False)

        if not os.path.exists(self.daily_summary):
            pd.DataFrame(columns=[
                'Date', 'Live_Trades', 'Study_Trades', 'Winners_Used', 'Losers_Studied',
                'Stage_1_1_Wins', 'Stage_1_2_Wins', 'Stage_1_5_Wins',
                'Win_Rate', 'Net_R', 'Net_Rs', 'Avg_Quality', 'Best_Setup', 'Verdict'
            ]).to_csv(self.daily_summary, index=False)

    def _load_learning_state(self):
        if os.path.exists(self.learning_state):
            with open(self.learning_state, 'r') as f:
                self.learning = json.load(f)
        else:
            self.learning = {
                'setup_performance': {},  # {setup_type: {trades, wins, losses, net_r, win_rate}}
                'symbol_performance': {},
                'hourly_performance': {},
                'last_updated': None
            }

    def _save_learning_state(self):
        self.learning['last_updated'] = datetime.now().isoformat()
        with open(self.learning_state, 'w') as f:
            json.dump(self.learning, f, indent=2)

    def get_ist_time(self) -> datetime:
        return datetime.utcnow() + timedelta(hours=5, minutes=30)

    def get_ist_time_str(self) -> str:
        return self.get_ist_time().strftime("%H:%M")

    def get_universe(self) -> List[str]:
        """Get universe with fallback"""
        universe_file = 'universe_fno.txt'

        if os.path.exists(universe_file):
            try:
                with open(universe_file, 'r') as f:
                    symbols = [line.strip() for line in f if line.strip() and not line.startswith('#')]
                if symbols:
                    logger.info(f"Loaded {len(symbols)} symbols from {universe_file}")
                    return symbols
            except Exception as e:
                logger.warning(f"Error reading universe file: {e}")

        # Fallback to built-in universe
        logger.info(f"Using built-in fallback universe ({len(self.fallback_universe)} symbols)")
        self.stats['errors'].append("Used fallback universe (file missing)")
        return self.fallback_universe

    def get_active_signal_count(self) -> int:
        if not os.path.exists(self.trade_journal):
            return 0
        df = pd.read_csv(self.trade_journal)
        return len(df[df['Status'] == 'OPEN'])

    def can_generate_signal(self) -> bool:
        return self.get_active_signal_count() < self.max_active_signals

    def get_timeframe_for_hour(self) -> str:
        ist = self.get_ist_time()
        if ist.hour == 9 or (ist.hour == 10 and ist.minute < 30):
            return "15m"
        return "30m"

    def fetch_data(self, symbol: str, timeframe: str) -> Optional[pd.DataFrame]:
        try:
            import yfinance as yf
            data = yf.download(symbol, period='1d', interval=timeframe, progress=False)

            if data is None or len(data) < 5:
                self.stats['data_fetch_failed'] += 1
                return None

            data['Typical_Price'] = (data['High'] + data['Low'] + data['Close']) / 3
            data['VWAP'] = (data['Typical_Price'] * data['Volume']).cumsum() / data['Volume'].cumsum()

            self.stats['data_fetch_success'] += 1
            return data
        except Exception as e:
            self.stats['data_fetch_failed'] += 1
            return None

    def get_setup_classification(self, setup_type: str) -> Tuple[str, float]:
        """
        Classify setup as WINNER, NEUTRAL, or LOSER
        Returns: (classification, win_rate)
        """
        if setup_type not in self.learning['setup_performance']:
            return ('NEUTRAL', 0.5)

        perf = self.learning['setup_type'][setup_type]

        if perf['trades'] < 3:
            return ('NEUTRAL', 0.5)

        win_rate = perf['wins'] / perf['trades']

        if win_rate >= 0.50:
            return ('WINNER', win_rate)
        elif win_rate <= 0.35:
            return ('LOSER', win_rate)
        else:
            return ('NEUTRAL', win_rate)

    def get_quality_threshold(self, classification: str) -> float:
        """Get quality threshold based on classification"""
        return self.quality_thresholds.get(classification, 6.0)

    def calculate_quality_score(self, symbol: str, data: pd.DataFrame, setup_type: str) -> Tuple[float, Dict]:
        score = 0
        factors = {}

        if len(data) < 5:
            return 0, {}

        price = data['Close'].iloc[-1]

        # 1. Trend Strength (0-2)
        ema_9 = data['Close'].ewm(span=9).mean().iloc[-1]
        ema_21 = data['Close'].ewm(span=21).mean().iloc[-1]

        trend_score = 2 if price > ema_9 > ema_21 else (1 if price > ema_9 or ema_9 > ema_21 else 0)
        factors['trend'] = trend_score
        score += trend_score

        # 2. Volume (0-2)
        vol_avg = data['Volume'].rolling(10).mean().iloc[-1]
        vol_ratio = data['Volume'].iloc[-1] / vol_avg if vol_avg > 0 else 0

        vol_score = 2 if vol_ratio > 1.5 else (1.5 if vol_ratio > 1.0 else (1 if vol_ratio > 0.8 else 0))
        factors['volume'] = vol_score
        score += vol_score

        # 3. Volatility (0-2)
        atr = (data['High'] - data['Low']).rolling(10).mean().iloc[-1]
        atr_pct = (atr / price) * 100

        vol_score = 2 if 0.3 <= atr_pct <= 3.0 else (1 if 0.2 <= atr_pct <= 4.0 else 0)
        factors['volatility'] = vol_score
        score += vol_score

        # 4. Momentum (0-2)
        rsi = self._calculate_rsi(data['Close'], 14).iloc[-1]
        mom_score = 2 if 35 <= rsi <= 70 else (1 if 30 <= rsi <= 80 else 0)
        factors['momentum'] = mom_score
        score += mom_score

        # 5. Time (0-1)
        ist_hour = self.get_ist_time().hour
        time_score = 1 if 10 <= ist_hour <= 13 else (0.5 if 9 <= ist_hour <= 14 else 0)
        factors['time'] = time_score
        score += time_score

        return score, factors

    def _calculate_rsi(self, prices: pd.Series, period: int = 14) -> pd.Series:
        delta = prices.diff()
        gain = (delta.where(delta > 0, 0)).rolling(window=period).mean()
        loss = (-delta.where(delta < 0, 0)).rolling(window=period).mean()
        rs = gain / loss
        return 100 - (100 / (1 + rs))

    def detect_setup(self, symbol: str, data: pd.DataFrame, timeframe: str) -> Optional[str]:
        if len(data) < 3:
            return None

        price = data['Close'].iloc[-1]
        high = data['High'].iloc[-1]
        low = data['Low'].iloc[-1]
        open_price = data['Open'].iloc[-1]
        vwap = data['VWAP'].iloc[-1]
        ist_hour = self.get_ist_time().hour

        # ORB Breakout (9:30-10:30, 15m)
        if timeframe == "15m" and ist_hour < 11 and len(data) >= 2:
            first_2 = data.iloc[:2]
            orb_high = first_2['High'].max()
            orb_low = first_2['Low'].min()

            if price > orb_high * 1.001:
                return "ORB_BREAKOUT_LONG"
            elif price < orb_low * 0.999:
                return "ORB_BREAKOUT_SHORT"

        # VWAP Pullback
        vwap_diff = abs(price - vwap) / price * 100
        if vwap_diff < 2.0:
            if price > vwap and data['Close'].iloc[-1] > data['Open'].iloc[-1]:
                return "VWAP_PULLBACK_LONG"
            elif price < vwap and data['Close'].iloc[-1] < data['Open'].iloc[-1]:
                return "VWAP_PULLBACK_SHORT"

        # Trend Continuation
        if len(data) >= 2:
            last_2 = data.iloc[-2:]
            if all(last_2['Close'] > last_2['Open']):
                return "TREND_CONTINUATION_LONG"
            elif all(last_2['Close'] < last_2['Open']):
                return "TREND_CONTINUATION_SHORT"

        # Range Expansion
        if len(data) >= 5:
            recent_range = (data['High'] - data['Low']).iloc[-5:].mean()
            if (high - low) > recent_range * 1.2:
                return "RANGE_EXPANSION_LONG" if price > open_price else "RANGE_EXPANSION_SHORT"

        return None

    def determine_stage(self, quality_score: float, threshold: float) -> Optional[RRStage]:
        # 1:5 needs threshold + 1.0
        if quality_score >= threshold + 1.0:
            return RRStage.RR_1_5
        # 1:2 needs threshold + 0.5
        elif quality_score >= threshold + 0.5:
            return RRStage.RR_1_2
        # 1:1 needs threshold
        elif quality_score >= threshold:
            return RRStage.RR_1_1
        return None

    def generate_signal(self, symbol: str, data: pd.DataFrame, timeframe: str) -> Optional[Signal]:
        setup_type = self.detect_setup(symbol, data, timeframe)
        if not setup_type:
            return None

        self.stats['setups_detected'] += 1

        # Get classification and threshold
        classification, win_rate = self.get_setup_classification(setup_type)
        threshold = self.get_quality_threshold(classification)

        # Update stats
        if classification == 'WINNER':
            self.stats['winners_found'] += 1
        elif classification == 'LOSER':
            self.stats['losers_found'] += 1
        else:
            self.stats['neutral_found'] += 1

        # Calculate quality
        quality_score, factors = self.calculate_quality_score(symbol, data, setup_type)

        # Check if meets threshold
        stage = self.determine_stage(quality_score, threshold)
        if not stage:
            return None

        # Determine mode
        mode = SignalMode.LIVE if classification == 'WINNER' else SignalMode.STUDY

        # Calculate position size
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
            targets = [price + stop_distance * i for i in [1, 2, 5]]
            sl = price - stop_distance
        else:
            targets = [price - stop_distance * i for i in [1, 2, 5]]
            sl = price + stop_distance

        qty = max(1, int(self.risk_amount / stop_distance))

        return Signal(
            symbol=symbol,
            direction="LONG" if "LONG" in setup_type else "SHORT",
            entry=round(price, 2),
            sl=round(sl, 2),
            targets=[round(t, 2) for t in targets],
            qty=qty,
            quality_score=quality_score,
            setup_type=setup_type,
            timeframe=timeframe,
            stage=stage,
            mode=mode,
            win_rate=win_rate,
            factors=factors,
            timestamp=self.get_ist_time().isoformat()
        )

    def send_telegram_message(self, message: str) -> bool:
        if not self.config.get('telegram_token') or not self.config.get('telegram_chat'):
            return False

        try:
            import requests
            url = f"https://api.telegram.org/bot{self.config['telegram_token']}/sendMessage"
            response = requests.post(url, json={
                'chat_id': self.config['telegram_chat'],
                'text': message,
                'parse_mode': 'HTML'
            }, timeout=10)
            return response.status_code == 200
        except:
            return False

    def send_signal_alert(self, signal: Signal, active_count: int):
        """Send signal alert with LIVE/STUDY tag"""

        if signal.mode == SignalMode.LIVE:
            emoji = "🎯"
            mode_text = "LIVE SIGNAL"
            action = "TRADE THIS"
        else:
            emoji = "📚"
            mode_text = "STUDY SIGNAL"
            action = "DO NOT TRADE - For Analysis"

        if signal.stage == RRStage.RR_1_5:
            stage_text = "1:5 RR"
            targets = f"T1:{signal.targets[0]} T2:{signal.targets[1]} T3:{signal.targets[2]}"
        elif signal.stage == RRStage.RR_1_2:
            stage_text = "1:2 RR"
            targets = f"T1:{signal.targets[0]} T2:{signal.targets[1]}"
        else:
            stage_text = "1:1 RR"
            targets = f"T1:{signal.targets[0]}"

        message = f"{emoji} <b>{mode_text} ({active_count}/10)</b>\n"
        message += f"━━━━━━━━━━━━━━━\n"
        message += f"Pattern: {signal.setup_type}\n"
        message += f"Win Rate: {signal.win_rate:.0%}\n"
        message += f"Quality: {signal.quality_score}/10\n"
        message += f"Stage: {stage_text}\n\n"
        message += f"Symbol: {signal.symbol}\n"
        message += f"Direction: {signal.direction}\n"
        message += f"Entry: Rs.{signal.entry}\n"
        message += f"Stop: Rs.{signal.sl}\n"
        message += f"Targets: {targets}\n"
        message += f"Qty: {signal.qty}\n\n"
        message += f"⚡ {action}\n"
        message += f"━━━━━━━━━━━━━━━"

        self.send_telegram_message(message)

    def send_status_summary(self):
        """Send status summary"""
        ist = self.get_ist_time()
        ist_str = ist.strftime("%H:%M IST")
        date_str = ist.strftime("%d %b %Y")

        active = self.get_active_signal_count()
        market_open = self.scan_start <= ist_str.replace(" IST", "") <= self.scan_end

        msg = f"<b>📊 V5R-PRO STATUS</b>\n"
        msg += f"━━━━━━━━━━━━━━━\n"
        msg += f"🕐 {ist_str} | {date_str}\n"
        msg += f"━━━━━━━━━━━━━━━\n\n"

        # Market status
        if market_open:
            msg += f"🟢 <b>Market OPEN</b>\n"
            msg += f"   Timeframe: {self.get_timeframe_for_hour()}\n\n"
        else:
            msg += f"🔴 <b>Market CLOSED</b>\n\n"

        # Pattern classification stats
        msg += f"<b>📈 Pattern Analysis:</b>\n"
        msg += f"   Winners (Live): {self.stats['winners_found']}\n"
        msg += f"   Neutral (Live): {self.stats['neutral_found']}\n"
        msg += f"   Losers (Study): {self.stats['losers_found']}\n\n"

        # Scan stats
        msg += f"<b>🔍 Scan Results:</b>\n"
        msg += f"   Symbols: {self.stats['symbols_scanned']}\n"
        msg += f"   Data OK: {self.stats['data_fetch_success']}\n"
        msg += f"   Data Fail: {self.stats['data_fetch_failed']}\n"
        msg += f"   Setups: {self.stats['setups_detected']}\n\n"

        # Signals
        msg += f"<b>🎯 Signals:</b>\n"
        msg += f"   Live: {self.stats['live_signals']}\n"
        msg += f"   Study: {self.stats['study_signals']}\n"
        msg += f"   Active: {active}/{self.max_active_signals}\n"

        # Errors
        if self.stats['errors']:
            msg += f"\n⚠️ <b>Notes:</b>\n"
            for err in self.stats['errors'][:2]:
                msg += f"   • {err}\n"

        msg += f"\n━━━━━━━━━━━━━━━\n"
        msg += f"<i>v{self.version} | Winners→Live | Losers→Study</i>"

        self.send_telegram_message(msg)

    def record_signal(self, signal: Signal):
        """Record signal to appropriate journal"""
        ist = self.get_ist_time()

        if signal.mode == SignalMode.LIVE:
            journal = self.trade_journal
            record_id = f"LIVE_{ist.strftime('%Y%m%d_%H%M%S')}_{signal.symbol}"
            self.stats['live_signals'] += 1
        else:
            journal = self.study_journal
            record_id = f"STUDY_{ist.strftime('%Y%m%d_%H%M%S')}_{signal.symbol}"
            self.stats['study_signals'] += 1

        new_row = {
            'TradeID': record_id,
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
            'Mode': signal.mode.value,
            'Win_Rate': signal.win_rate,
            'Status': 'OPEN',
            'DayOfWeek': ist.strftime('%A'),
            'Hour': ist.hour,
            'Factors': json.dumps(signal.factors)
        }

        df = pd.read_csv(journal)
        df = pd.concat([df, pd.DataFrame([new_row])], ignore_index=True)
        df.to_csv(journal, index=False)

        # Send alert
        self.send_signal_alert(signal, self.get_active_signal_count())

    def update_learning_from_closed_trades(self):
        """Update learning state from recently closed trades"""
        if not os.path.exists(self.trade_journal):
            return

        df = pd.read_csv(self.trade_journal)
        closed = df[df['Status'] == 'CLOSED']

        if len(closed) == 0:
            return

        # Group by setup_type and calculate performance
        for setup_type in closed['Setup_Type'].unique():
            setup_trades = closed[closed['Setup_Type'] == setup_type]

            wins = len(setup_trades[setup_trades['PnL_R'] > 0])
            losses = len(setup_trades[setup_trades['PnL_R'] <= 0])
            total = len(setup_trades)
            net_r = setup_trades['PnL_R'].sum()

            self.learning['setup_performance'][setup_type] = {
                'trades': total,
                'wins': wins,
                'losses': losses,
                'net_r': float(net_r),
                'win_rate': wins / total if total > 0 else 0
            }

        self._save_learning_state()
        logger.info(f"Learning updated: {len(closed)} closed trades analyzed")

    def run_once(self):
        """Main scan cycle"""
        ist = self.get_ist_time()
        ist_str = ist.strftime("%H:%M")

        logger.info(f"=" * 60)
        logger.info(f"V5R-Pro v{self.version} | IST: {ist_str}")
        logger.info(f"=" * 60)

        # Reset stats
        self.stats = {
            'symbols_scanned': 0, 'data_fetch_success': 0, 'data_fetch_failed': 0,
            'setups_detected': 0, 'winners_found': 0, 'losers_found': 0, 'neutral_found': 0,
            'live_signals': 0, 'study_signals': 0, 'errors': []
        }

        # Check market hours
        if not (self.scan_start <= ist_str <= self.scan_end):
            logger.info("Market closed")
            self.send_status_summary()
            return

        # Update learning from past trades
        self.update_learning_from_closed_trades()

        # Check signal limit
        if not self.can_generate_signal():
            logger.info(f"Max signals reached ({self.get_active_signal_count()}/{self.max_active_signals})")
            self.send_status_summary()
            return

        # Get universe with fallback
        symbols = self.get_universe()
        self.stats['symbols_scanned'] = len(symbols)

        timeframe = self.get_timeframe_for_hour()
        logger.info(f"Scanning {len(symbols)} symbols on {timeframe}")

        # Scan
        for symbol in symbols:
            if not self.can_generate_signal():
                break

            data = self.fetch_data(symbol, timeframe)
            if data is None:
                continue

            signal = self.generate_signal(symbol, data, timeframe)
            if signal:
                self.record_signal(signal)
                logger.info(f"{'🎯' if signal.mode == SignalMode.LIVE else '📚'} {signal.mode.value}: {signal.symbol} {signal.setup_type} (Win:{signal.win_rate:.0%})")

        # Update summary
        self._update_daily_summary()

        # Send status
        self.send_status_summary()

        logger.info(f"Complete: {self.stats['live_signals']} live, {self.stats['study_signals']} study")

    def _update_daily_summary(self):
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

        summary = {
            'Date': str(today),
            'Live_Trades': len(today_df),
            'Study_Trades': self.stats['study_signals'],
            'Winners_Used': self.stats['winners_found'],
            'Losers_Studied': self.stats['losers_found'],
            'Stage_1_1_Wins': len(closed[(closed['Stage'] == '1:1') & (closed['PnL_R'] > 0)]),
            'Stage_1_2_Wins': len(closed[(closed['Stage'] == '1:2') & (closed['PnL_R'] > 0)]),
            'Stage_1_5_Wins': len(closed[(closed['Stage'] == '1:5') & (closed['PnL_R'] > 0)]),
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
            if scanner.get_ist_time_str() > scanner.scan_end:
                break
            scanner.run_once()
            time.sleep(900)
    else:
        print("Usage: python scanner_v5r_pro.py [--once|--loop]")
