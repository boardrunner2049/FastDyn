#!/usr/bin/env bash
# Original and rewritten cohorts have their own six balanced blocks of flights.
set -euo pipefail
source "$(dirname "$0")/common.sh"
: "${FLIGHT_CPUS:?Set the two logical CPUs for the flight processes}"
: "${OBSERVER_CPU:?Set a separate logical CPU for the observer}"
a="$WORK/arducopter"
fw="$repo/tools/trebuchet/firmware/arducopter"
mkdir -p "$a" "$WORK/layouts"
export SCOPT_ENVLAYOUT_PATH="$WORK/layouts"
for exe in "$PIN_QEMU" "$TREBUCHET_QEMU"; do
    hash=$(sha256sum "$exe" | cut -d' ' -f1)
    "$py" -m scopt envlayout produce --exe "$exe" --out "$WORK/layouts/$hash.json"
done
pinlayout="$WORK/layouts/$(sha256sum "$PIN_QEMU" | cut -d' ' -f1).json"
layout="$WORK/layouts/$(sha256sum "$TREBUCHET_QEMU" | cut -d' ' -f1).json"
"$py" -c 'from fastdyn.fmu_build import build_fmu, resolve; build_fmu(resolve("configs/copter462.toml"))'
build_options=()
if [[ -n "${ARM_LIBRARY_DIR:-}" ]]; then build_options+=(--library-dir "$ARM_LIBRARY_DIR"); fi
"$py" "$fw/build.py" "$a" --jobs 8 "${build_options[@]}"
elf="$a/arducopter-courbet-o0.elf"
"$py" "$fw/prepare_o0_mission.py" --elf "$elf" --plugin "$RELEASE_PLUGIN" --qemu "$TREBUCHET_QEMU" --output "$a/original"
"$here/profiler.sh"
export FASTDYN_MAVLINK_FIRMWARE_PORT=13651 FASTDYN_MAVLINK_GCS_PORT=13652
export GPS_INPUT_PORT=13653 FASTDYN_MAVCESIUM_PORT=5461
"$py" "$here/courbet_rewrite.py" profile --config "$a/original/mission.toml" \
    --profiler "$GUEST_WORK/profiler/libtbprof.so" --output "$a/profile"
"$py" "$here/courbet_rewrite.py" rewrite --config "$a/original/mission.toml" \
    --board-profile "$a/original/profile.toml" --firmbolt "$FIRMBOLT_SRC" \
    --tbprof "$a/profile/guest.tbprof" --output "$a/rewritten"
for role in pin-original pin-raw pin-joint-reference pin-joint-guest; do
    source_guest=original
    if [[ $role == pin-joint-guest ]]; then source_guest=rewritten; fi
    "$py" "$fw/private_mission.py" --source "$a/$source_guest/mission.toml" --qemu "$PIN_QEMU" --output "$a/$role"
done
"$py" "$runner/arducopter_raw_training.py" --repo "$repo" --baseline "$a/pin-raw/mission.toml" \
    --work "$a/pin-raw/work" --output "$a/pin-raw/training"
for guest in original rewritten; do
    training="$a/$guest/training"
    if ! "$py" "$runner/arducopter_training.py" --runtime-source "$repo" --repo "$repo" \
        --config "$a/$guest/mission.toml" --work "$a/$guest/work" --output "$training"; then
        guest_elf="$elf"
        if [[ $guest == rewritten ]]; then guest_elf="$a/rewritten/firmware.elf"; fi
        "$py" "$here/retry_courbet.py" "$training" "$guest_elf"
        "$py" "$here/qualify.py" --training "$training" --repo "$repo" --work "$a/$guest/work"
    fi
    cpus="$FLIGHT_CPUS"
    observer="$OBSERVER_CPU"
    if [[ $guest == original ]]; then
        arms=(--baseline "$a/pin-original/mission.toml" --raw-training "$a/pin-raw/training")
    else
        cpus="${REWRITTEN_FLIGHT_CPUS:-$FLIGHT_CPUS}"
        observer="${REWRITTEN_OBSERVER_CPU:-$OBSERVER_CPU}"
        arms=(--baseline "$a/pin-joint-reference/mission.toml" --rewritten "$a/pin-joint-guest/mission.toml")
    fi
    taskset -c "$cpus" "$py" "$runner/arducopter_stages.py" "${arms[@]}" \
        --training "$training" --debug "$elf" --envlayout "$layout" --reference-envlayout "$pinlayout" \
        --observer-cpu "$observer" --blocks 6 --output "$a/$guest-pin-final"
    "$py" "$runner/arducopter_stage_tables.py" --root "$a/$guest-pin-final" --training "$training" \
        --out "$WORK/results/arducopter-$guest"
done
