// Golos.app's own executable. It loads Python into this very process and runs the golos package from the project
// folder, so macOS sees one program, Golos, and gives the microphone and keyboard permissions to it instead of to
// Terminal or python. Because the Python code stays outside the app, updating it does not change the app's signature,
// and the permissions survive.
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "paths.h"  // written by install.sh: GOLOS_APP, GOLOS_ROOT, GOLOS_PYTHON, GOLOS_LIBPYTHON

static int show_alert = 0;  // only when opened from Finder: nobody would see stderr

static int fail(const char *reason) {
    fprintf(stderr, "Golos: %s\n", reason);
    if (show_alert)
        execl("/usr/bin/osascript", "osascript", "-e", "on run argv", "-e",
              "display alert \"Golos не запустился\" message \"Запустите install.sh ещё раз. \" & (item 1 of argv)",
              "-e", "end run", reason, (char *)NULL);
    return 1;
}

int main(int argc, char **argv) {
    char log_path[2048];
    const char *home = getenv("GOLOS_HOME");
    const char *user = getenv("HOME");
    if (home)
        snprintf(log_path, sizeof log_path, "%s", home);
    else
        snprintf(log_path, sizeof log_path, "%s/Library/Application Support/Golos", user ? user : "/tmp");
    mkdir(log_path, 0700);
    strncat(log_path, "/launch.log", sizeof log_path - strlen(log_path) - 1);
    if (argc == 1 && !isatty(STDERR_FILENO)) {
        show_alert = 1;
        // Keep Python's own error messages.
        if (freopen(log_path, "w", stderr)) setvbuf(stderr, NULL, _IONBF, 0);
    }

    setenv("GOLOS_APP", GOLOS_APP, 1);
    unsetenv("PYTHONHOME");
    unsetenv("PYTHONPATH");
    unsetenv("PYTHONEXECUTABLE");
    unsetenv("__PYVENV_LAUNCHER__");
    // Python from python.org has no certificates of its own until the user installs them.
    if (access("/etc/ssl/cert.pem", R_OK) == 0) setenv("SSL_CERT_FILE", "/etc/ssl/cert.pem", 0);

    if (chdir(GOLOS_ROOT) != 0) return fail("project folder not found: " GOLOS_ROOT);
    void *python = dlopen(GOLOS_LIBPYTHON, RTLD_NOW | RTLD_GLOBAL);
    if (!python) return fail(dlerror());
    int (*run)(int, char **) = (int (*)(int, char **))dlsym(python, "Py_BytesMain");
    if (!run) return fail("Py_BytesMain not found");

    char **args = calloc((size_t)argc + 3, sizeof *args);
    if (!args) return fail("out of memory");
    args[0] = GOLOS_PYTHON;  // makes Python use the virtual environment this belongs to
    args[1] = "-m";
    args[2] = "golos";
    for (int i = 1; i < argc; i++) args[i + 2] = argv[i];
    int code = run(argc + 2, args);
    if (code != 0) return fail("details: golos.log and launch.log in ~/Library/Application Support/Golos");
    return 0;
}
