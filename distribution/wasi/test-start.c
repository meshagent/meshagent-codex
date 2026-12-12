#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

/*
 * Open the guest with a root preopen. Restore the per-package working
 * directory in wasi-libc before Rust's test harness starts. Consume the
 * marker so child commands can select their own working directories.
 */
__attribute__((constructor)) static void set_test_working_directory(void) {
    const char *directory = getenv("FLOCKER_CODEX_TEST_CWD");
    if (directory == NULL)
        return;
    if (chdir(directory) != 0) {
        perror("set Codex test working directory");
        _Exit(126);
    }
    if (unsetenv("FLOCKER_CODEX_TEST_CWD") != 0) {
        perror("clear Codex test working directory");
        _Exit(126);
    }
}
