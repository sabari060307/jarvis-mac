// Runs jarvis-wake as a child so macOS ties microphone access to this app.
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/wait.h>
#include <unistd.h>
static volatile pid_t child = 0;
static void forward(int s) { if (child > 0) kill(child, SIGINT); }
int main(void) {
    char cmd[1024];
    snprintf(cmd, sizeof cmd, "%s/.local/bin/jarvis-wake", getenv("HOME"));
    signal(SIGTERM, forward); signal(SIGINT, forward);
    child = fork();
    if (child == 0) {
        signal(SIGTERM, SIG_DFL); signal(SIGINT, SIG_DFL);
        execl(cmd, cmd, "--background", "--mic", "MacBook Air Microphone", "--threshold", "0.35", (char *)0);
        _exit(127);
    }
    int st;
    while (waitpid(child, &st, 0) < 0) {}
    return WIFEXITED(st) ? WEXITSTATUS(st) : 1;
}
