#!/bin/bash
# Keep this Mac awake indefinitely (display, idle, disk, system asserts).
# Run in a terminal tab and leave it, or:  nohup ./mac_keep_awake.sh &
#
# ALSO do once in System Settings:
#   Battery > Options > "Prevent automatic sleeping on power adapter
#   when the display is off" -> ON
#   Lock Screen > "Turn display off on power adapter when inactive" -> Never
#
# Verify it's working:  pmset -g assertions   (look for PreventUserIdleSystemSleep)
echo "caffeinate running — this Mac will not sleep. Ctrl-C to stop."
exec caffeinate -dims
