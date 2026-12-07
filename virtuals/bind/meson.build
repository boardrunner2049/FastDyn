# BIND collection plugin: samples one firmware function for formula recovery.
#
# The plugin tells float memory accesses from integer ones by disassembling the function
# with Capstone, so it is compiled only where Capstone's development files are installed.
# It is inert at run time unless a configuration enables it with [CPU.cpu0.plugins.bind].

bind_capstone = dependency('capstone', required: false)

if bind_capstone.found()
  deps += [bind_capstone, dependency('threads')]
  srcs += files(
    'runtime/bind_plugin.c',
    'runtime/bind_settings.c',
    'runtime/bind_variables.c',
    'runtime/bind_registers.c',
    'runtime/bind_random.c',
    'runtime/bind_objects.c',
    'runtime/bind_instruction_class.c',
    'runtime/bind_path_log.c',
    'runtime/bind_function_mode.c',
    'runtime/bind_stage_mode.c',
  )
  message('bind plugin: enabled')
else
  message('bind plugin: Capstone development files were not found; skipping. ' +
          'Install libcapstone-dev to enable it.')
endif
