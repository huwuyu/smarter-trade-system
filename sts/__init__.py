"""STS — Smarter Trade System.

分层：
- sts.data      行情/资金/两融/行业等数据适配
- sts.strategy  信号引擎、起爆规则、扫描器
- sts.backtest  组合回测与参数实验
- sts.monitor   独立监控进程
- sts.experience 经验库（按周期位置检索历史成败案例）
- sts.ui        Streamlit 界面
"""

__version__ = "0.2.0"
