"""
Signal Hunter — 重写版入口（通过此文件跳转至新系统）
架构：hunter/config + data + structure + filter + hunter + notifier + main
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from hunter.main import main

if __name__ == "__main__":
    main()
