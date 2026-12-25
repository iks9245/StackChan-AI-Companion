/* Main executable of "StackChan Bridge.app": run the Python bridge as a child process.
 *
 * macOS grants Bluetooth and Accessibility to the app responsible for a process. Going
 * through this small bundle keeps those permissions away from Python, Codex and
 * Antigravity. tools/install-macos.py defines PYTHON and BRIDGE at compile time.
 */
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;
static volatile sig_atomic_t child;

static void forward(int sig) {
    if (child > 0) kill((pid_t)child, sig);
}

int main(int argc, char **argv) {
    char *fixed[] = {PYTHON, "-E", "-s", "-B", BRIDGE, "--desktop"};
    const int count = sizeof fixed / sizeof *fixed;
    char **args = calloc((size_t)(count + argc), sizeof *args);
    if (!args) return 1;
    for (int i = 0; i < count; ++i) args[i] = fixed[i];
    for (int i = 1; i < argc; ++i) args[count + i - 1] = argv[i];

    char log[1024];
    const char *home = getenv("HOME");
    snprintf(log, sizeof log, "%s/Library/Logs/StackChanBridge.log", home ? home : "");
    posix_spawn_file_actions_t files;
    posix_spawn_file_actions_init(&files);
    int out = open(log, O_WRONLY | O_CREAT | O_TRUNC, 0600);  /* only the latest run */
    if (out >= 0) {
        posix_spawn_file_actions_adddup2(&files, out, STDOUT_FILENO);
        posix_spawn_file_actions_adddup2(&files, out, STDERR_FILENO);
        if (out > STDERR_FILENO) posix_spawn_file_actions_addclose(&files, out);
    }

    /* Hold termination signals until the child's pid is known; the child must not inherit that. */
    sigset_t held, before;
    sigemptyset(&held);
    sigaddset(&held, SIGTERM);
    sigaddset(&held, SIGINT);
    sigaddset(&held, SIGHUP);
    sigprocmask(SIG_BLOCK, &held, &before);
    struct sigaction action = {0};
    action.sa_handler = forward;
    sigaction(SIGTERM, &action, NULL);
    sigaction(SIGINT, &action, NULL);
    sigaction(SIGHUP, &action, NULL);
    posix_spawnattr_t attributes;
    posix_spawnattr_init(&attributes);
    posix_spawnattr_setsigmask(&attributes, &before);
    posix_spawnattr_setflags(&attributes, POSIX_SPAWN_SETSIGMASK);

    pid_t pid;
    if (posix_spawn(&pid, PYTHON, &files, &attributes, args, environ)) return 127;
    child = pid;
    sigprocmask(SIG_SETMASK, &before, NULL);
    int status;
    while (waitpid(pid, &status, 0) < 0)
        if (errno != EINTR) return 1;
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}
