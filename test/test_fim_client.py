#!/usr/bin/env python3
import time

__author__ = 'Martin Pecka'

from fim_client import FIM

fim = FIM()

fim.show_statusbar(False)
time.sleep(3)
fim.display_popup_text("ěščřžýáíéqwertzuiopasdfghjklůyxcvbnm,")
time.sleep(300)
fim.hide_popup_text()