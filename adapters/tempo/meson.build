# Optional dependency direction: FastDyn -> installed Tempo, never the reverse.
tempo_dep = dependency('tempo', required: false)
budget_json_dep = dependency('json-c', required: false)
if tempo_dep.found() and budget_json_dep.found()
  fastdyn_tempo = shared_library('fastdyn_tempo', 'tempo.c', 'budget_client.c',
    include_directories: include_directories('../../include'),
    dependencies: [tempo_dep, budget_json_dep], install: true,
    c_args: ['-std=c11', '-Wall', '-Wextra', '-Werror'])
  fastdyn_tempo_probe = executable('fastdyn_tempo_probe', 'probe.c',
    include_directories: include_directories('../../include'), dependencies: tempo_dep,
    link_with: fastdyn_tempo, c_args: ['-std=c11', '-Wall', '-Wextra', '-Werror'])
  install_headers('../../include/fastdyn/tempo.h', '../../include/fastdyn/budget_client.h',
    subdir: 'fastdyn')
else
  message('native Tempo adapter: installed tempo/json-c SDK unavailable; skipping')
endif
