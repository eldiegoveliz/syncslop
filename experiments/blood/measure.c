/* Runs one program from a tiny parent, so its peak memory is its own. Prints
   "exit wall_s user_s system_s peak_kib" on stderr. Usage: measure INPUT OUTPUT PROGRAM [ARGUMENTS] */
#include <fcntl.h>
#include <stdio.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static double seconds(struct timeval t) { return t.tv_sec + t.tv_usec / 1e6; }

int main(int count, char **words) {
    if (count < 4) return 2;
    int in = open(words[1], O_RDONLY), out = open(words[2], O_WRONLY | O_CREAT | O_TRUNC, 0600);
    if (in < 0 || out < 0) return 2;
    struct timespec a, b;
    clock_gettime(CLOCK_MONOTONIC, &a);
    pid_t child = fork();
    if (child < 0) return 2;
    if (!child) {
        dup2(in, 0);
        dup2(out, 1);
        execv(words[3], words + 3);
        _exit(127);
    }
    int status;
    struct rusage use;
    if (wait4(child, &status, 0, &use) < 0) return 2;
    clock_gettime(CLOCK_MONOTONIC, &b);
    fprintf(stderr, "%d %.6f %.6f %.6f %ld\n", WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status),
            b.tv_sec - a.tv_sec + (b.tv_nsec - a.tv_nsec) / 1e9, seconds(use.ru_utime), seconds(use.ru_stime), use.ru_maxrss);
    return 0;
}
