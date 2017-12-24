#!/usr/bin/env python3
import os
import time
import RPi.GPIO as GPIO
import sys

BUTTON_OFF = GPIO.LOW
BUTTON_ID = 17

GPIO.setmode(GPIO.BCM)
GPIO.setup(BUTTON_ID, GPIO.IN, pull_up_down=GPIO.PUD_DOWN)  # Button to GPIO BCM17

# busy-waiting with 1s interval isn't a problem here, since we don't really need to react instantly

print("Poweroff button daemon ready")

block_poweroff_file = os.path.join(os.environ.get("HOME", "/home/pi"), ".nopoweroff")
try:
    while True:
        button_state = GPIO.input(BUTTON_ID)
        if button_state == BUTTON_OFF and not os.path.exists(block_poweroff_file):
            os.system("sudo shutdown -h now")
            break
        time.sleep(1)
except:
    GPIO.cleanup()
