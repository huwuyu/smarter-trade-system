"""Streamlit 入口：``streamlit run app.py``。

真正的界面与路由在 :mod:`sts.ui.shell`；这里只保留启动壳。
"""
from sts.ui.shell import main

if __name__ == "__main__":
    main()
