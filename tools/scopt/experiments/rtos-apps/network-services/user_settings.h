#ifndef BENCH_WOLF_SETTINGS_H
#define BENCH_WOLF_SETTINGS_H
/* Cortex-M3 with a callback transport and a host-supplied entropy source. */
#define SINGLE_THREADED
#define WOLFSSL_USER_IO
#define NO_FILESYSTEM
#define NO_WRITEV
#define NO_DEV_RANDOM
#define WOLFSSL_NO_SOCK
#define WOLFSSL_IGNORE_FILE_WARN
#define CUSTOM_RAND_GENERATE_SEED service_seed
#define HAVE_HASHDRBG
#define WOLFSSL_TLS13
#define HAVE_HKDF
#define HAVE_TLS_EXTENSIONS
#define HAVE_SUPPORTED_CURVES
#define HAVE_ECC
#define ECC_USER_CURVES
#define ECC_TIMING_RESISTANT
#define WOLFSSL_SP_MATH
#define WOLFSSL_HAVE_SP_ECC
#define WOLFSSL_SP_SMALL
#define HAVE_AESGCM
#define NO_RSA
#define NO_DH
#define NO_DSA
#define NO_DES3
#define NO_RC4
#define NO_PSK
#define NO_OLD_TLS
#define NO_SESSION_CACHE
#define NO_MD4
#define NO_MD5
#define NO_PWDBASED
/* Fixed benchmark clock within the pinned example certificates' validity. */
#define XTIME(t) ((void)(t), 1782864000L)
#endif
