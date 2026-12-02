
srcs += files('runtime_sdk.c', 'utils/heap_ledger.c')

subdir('introspection')
subdir('function_counter')
subdir('function_tracer')
subdir('object_sanitizer')
subdir('heap_sanitizer')
subdir('heap_profile')
subdir('leak_sanitizer')
subdir('variable_watch')
subdir('world')

if get_option('device_models')
    subdir('mmio_opt')
endif

if get_option('enable_phy')
    subdir('physics')
endif

if get_option('enable_libfuzz') or get_option('enable_aflnet')
	subdir('fuzzer')
endif
