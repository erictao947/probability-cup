# Disable all sleep/hibernate timers while on AC power (run as Administrator
# once; persists across reboots).
#
# ALSO check manually: Settings > System > Power & battery > Screen and sleep
#   "When plugged in, put my device to sleep after" -> Never
#
# Verify:  powercfg /query SCHEME_CURRENT SUB_SLEEP

powercfg /change standby-timeout-ac 0
powercfg /change hibernate-timeout-ac 0
powercfg /change monitor-timeout-ac 0
powercfg /change disk-timeout-ac 0
# keep battery behaviour untouched so an unplugged laptop can still sleep

Write-Host "AC sleep/hibernate/display timers disabled. Battery timers unchanged."
Write-Host "For runtime inhibition that auto-releases on battery, run: python keep_awake.py"
