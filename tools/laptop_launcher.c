/* Clickable Linux bootstrap: find the adjacent zipapp and start Python directly. */
#include <limits.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#ifndef SYNCSLOP_LICENSE
#error "Build with tools/build_laptop_launcher.py to embed the license notice"
#endif
static const char syncslop_license[] __attribute__((used)) = SYNCSLOP_LICENSE;

int main(void) {
    char executable[PATH_MAX], program[PATH_MAX];
    ssize_t length = readlink("/proc/self/exe", executable, sizeof(executable) - 1);
    if (length < 0 || (size_t)length >= sizeof(executable) - 1) {
        perror("Find installer");
        return 1;
    }
    executable[length] = '\0';
    char *slash = strrchr(executable, '/');
    if (!slash) return 1;
    *slash = '\0';
    int written = snprintf(program, sizeof(program), "%s/syncslop-reporter.pyz", executable);
    if (written < 0 || (size_t)written >= sizeof(program)) return 1;
    execlp("python3", "python3", program, (char *)NULL);
    perror("Start Python reporter");
    return 1;
}
