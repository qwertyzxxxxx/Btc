"""
V10.8.8 Sovereign Evolution — 系统入口脚本
将执行权移交给 signal_bot.main 主调度器。
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from signal_bot.main import main

if __name__ == "__main__":
    main()
