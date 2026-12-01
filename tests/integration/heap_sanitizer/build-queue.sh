#!/usr/bin/env bash
set -eu
repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)
kernel=${1:-${FREERTOS_KERNEL:-"$repo_root/tests/plugin_testcases/sources/FreeRTOS-Kernel"}}
out=${2:-"$repo_root/tests/binaries/heap_sanitizer/queue_workload.elf"}
extra=()
case "${3:-baseline}" in
    baseline) ;;
    introduced-leak) extra=(-Wl,--wrap=vQueueDelete tests/integration/leak_sanitizer/introduced.c) ;;
    *) echo "expected baseline or introduced-leak" >&2; exit 2 ;;
esac
pin=dbf70559b27d39c1fdb68dfb9a32140b6a6777a0
test "$(git -C "$kernel" rev-parse HEAD)" = "$pin"
cd "$repo_root"
board=tests/firmwares/freertos_stm32f429i_discovery
mkdir -p "$(dirname "$out")"
arm-none-eabi-gcc -mcpu=cortex-m4 -mthumb -mfpu=fpv4-sp-d16 -mfloat-abi=hard \
    "${extra[@]}" -g -O0 -ffreestanding -ffunction-sections -fdata-sections -nostdlib \
    -I"$board" -I"$kernel/include" -I"$kernel/portable/GCC/ARM_CM4F" \
    "$board/main.c" tests/integration/heap_sanitizer/queue_workload.c \
    "$kernel/tasks.c" "$kernel/list.c" "$kernel/queue.c" \
    "$kernel/portable/GCC/ARM_CM4F/port.c" "$kernel/portable/MemMang/heap_4.c" \
    -Wl,--wrap=vTaskDelay,--gc-sections -Wl,-T,"$board/stm32f429_flash.ld" -lgcc -o "$out"
