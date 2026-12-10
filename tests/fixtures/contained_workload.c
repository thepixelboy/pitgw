/* Harmless Linux qualification fixture. Uses only synthetic pipe traffic. */
#define _POSIX_C_SOURCE 200809L
#ifdef __linux__
#define _GNU_SOURCE
#include <errno.h>
#include <sys/syscall.h>
#endif
#include <signal.h>
#include <stdlib.h>
#include <unistd.h>

static volatile sig_atomic_t term_count;

static void term_seen(int signal_number)
{
    (void)signal_number;
    term_count = 1;
}

int main(void)
{
    static const char banner[] = "PITGW_PHASE_2C_SYNTHETIC_9f64\n";
#ifdef __linux__
    /* No namespace or process can be created by these two probes. */
    if (syscall(SYS_unshare, 0) != -1 || errno != EPERM)
        return 6;
    if (syscall(SYS_clone3, NULL, 0) != -1 || errno != ENOSYS)
        return 7;
#endif
    const char *descendant = getenv("PITGW_TEST_DESCENDANT");
    if (descendant != NULL) {
        struct sigaction action = {.sa_handler = term_seen};
        if (sigemptyset(&action.sa_mask) < 0 || sigaction(SIGTERM, &action, NULL) < 0)
            return 2;
        int ready[2];
        if (pipe(ready) < 0)
            return 3;
        pid_t pid = fork();
        if (pid < 0)
            return 3;
        if (pid == 0) {
            close(ready[0]);
            if (setsid() < 0)
                _exit(4);
            if (write(ready[1], "R", 1) != 1)
                _exit(4);
            close(ready[1]);
            for (;;)
                pause();
        }
        close(ready[1]);
        char ready_byte;
        if (read(ready[0], &ready_byte, 1) != 1 || ready_byte != 'R')
            return 4;
        close(ready[0]);
    }
    if (write(STDOUT_FILENO, banner, sizeof(banner) - 1) != sizeof(banner) - 1)
        return 5;
    if (descendant != NULL)
        for (;;)
            pause();
    char byte;
    while (read(STDIN_FILENO, &byte, sizeof(byte)) > 0) {
    }
    return 0;
}
