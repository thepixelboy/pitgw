/* Private Linux launcher. All Python API calls run before clone or in the parent. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#define PY_SSIZE_T_CLEAN
#include <Python.h>

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <linux/audit.h>
#include <linux/filter.h>
#include <linux/prctl.h>
#include <linux/sched.h>
#include <linux/seccomp.h>
#include <linux/magic.h>
#include <signal.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/vfs.h>
#include <unistd.h>

#if defined(__x86_64__) && !defined(__ILP32__)
#define NATIVE_ARCH AUDIT_ARCH_X86_64
#elif defined(__aarch64__) && !defined(__ILP32__)
#define NATIVE_ARCH AUDIT_ARCH_AARCH64
#else
#error "Unsupported launcher architecture"
#endif

#define NAMESPACE_FLAGS (CLONE_NEWCGROUP | CLONE_NEWIPC | CLONE_NEWNET | CLONE_NEWNS | \
                         CLONE_NEWPID | CLONE_NEWUSER | CLONE_NEWUTS)
#define LOAD(field) BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, field))
#define EQ(value, yes, no) BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, value, yes, no)
#define DENY(error) BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | (error))

/* The adapter retains clone3. This filter is installed only in the gated child.
 * Audit the ABI before reading syscall arguments. x32 shares the x86_64 audit ID.
 */
static int restrict_workload(void)
{
    struct sock_filter filter[] = {
        LOAD(arch),
        EQ(NATIVE_ARCH, 1, 0),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_KILL_PROCESS),
        LOAD(nr),
#if defined(__x86_64__)
        BPF_JUMP(BPF_JMP | BPF_JSET | BPF_K, 0x40000000U, 0, 1),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_KILL_PROCESS),
#endif
        EQ(SYS_clone3, 0, 1),
        DENY(ENOSYS),
        EQ(SYS_unshare, 1, 0),
        EQ(SYS_setns, 0, 1),
        DENY(EPERM),
        EQ(SYS_clone, 0, 3),
        LOAD(args[0]),
        BPF_JUMP(BPF_JMP | BPF_JSET | BPF_K, NAMESPACE_FLAGS, 0, 1),
        DENY(EPERM),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),
    };
    struct sock_fprog program = {
        .len = (unsigned short)(sizeof(filter) / sizeof(filter[0])),
        .filter = filter,
    };
    if (syscall(SYS_prctl, PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) < 0)
        return -1;
    return (int)syscall(SYS_seccomp, SECCOMP_SET_MODE_FILTER, 0, &program);
}

enum { STDIN_PIPE, STDOUT_PIPE, STDERR_PIPE, EXEC_FILE, GATE, REPORT, WORKDIR, CGROUP, N_FDS };
enum { READY = 0, DESCRIPTORS = 1, SIGNALS, FILTER, PROFILE, GATE_ERROR, EXEC_ERROR };

static void record(int fd, int stage, int detail)
{
    int message[2] = {stage, detail};
    ssize_t written;
    do {
        written = write(fd, message, sizeof(message));
    } while (written < 0 && errno == EINTR);
}

static _Noreturn void fail_child(int fd, int stage, int detail)
{
    record(fd, stage, detail);
    _exit(125);
}

static _Noreturn void run_child(
    const int *fds, char *const *argv, char *const *environment, const char *profile,
    size_t profile_len)
{
    struct sigaction action = {.sa_handler = SIG_DFL};
    sigset_t empty;
    char release = 0;
    ssize_t length;
    int attr;
    int report = fds[REPORT];

    if (fchdir(fds[WORKDIR]) < 0)
        fail_child(report, DESCRIPTORS, errno);
    for (int i = STDIN_PIPE; i <= REPORT; ++i) {
        if (dup3(fds[i], i, i >= EXEC_FILE ? O_CLOEXEC : 0) < 0)
            fail_child(report, DESCRIPTORS, errno);
    }
    report = REPORT;
    /* Closes inherited management fds and every inherited copy of the gate writer. */
    if (syscall(SYS_close_range, REPORT + 1U, UINT_MAX, 0) < 0)
        fail_child(report, DESCRIPTORS, errno);
    if (sigemptyset(&action.sa_mask) < 0 || sigemptyset(&empty) < 0)
        fail_child(report, SIGNALS, errno);
    for (int signum = 1; signum < NSIG; ++signum) {
        if (signum == SIGKILL || signum == SIGSTOP)
            continue;
        if (sigaction(signum, &action, NULL) < 0 && errno != EINVAL)
            fail_child(report, SIGNALS, errno);
    }
    if (restrict_workload() < 0)
        fail_child(report, FILTER, errno);

    /* A mandatory immediate stack keeps the existing host confinement in force. */
    attr = open("/proc/thread-self/attr/apparmor/current", O_WRONLY | O_CLOEXEC);
    if (attr < 0)
        fail_child(report, PROFILE, errno);
    do {
        length = write(attr, profile, profile_len);
    } while (length < 0 && errno == EINTR);
    if (length != (ssize_t)profile_len)
        fail_child(report, PROFILE, length < 0 ? errno : EIO);
    if (close(attr) < 0)
        fail_child(report, PROFILE, errno);
    if (sigprocmask(SIG_SETMASK, &empty, NULL) < 0)
        fail_child(report, SIGNALS, errno);

    record(report, READY, 0);
    do {
        length = read(GATE, &release, sizeof(release));
    } while (length < 0 && errno == EINTR);
    if (length == 0)
        _exit(125);
    if (length != 1 || release != 'G')
        fail_child(report, GATE_ERROR, length < 0 ? errno : EINVAL);
    if (close(GATE) < 0)
        fail_child(report, DESCRIPTORS, errno);
    syscall(SYS_execveat, EXEC_FILE, "", argv, environment, AT_EMPTY_PATH);
    fail_child(report, EXEC_ERROR, errno);
}

static int vector(PyObject *items, char **output, size_t *total, int required)
{
    Py_ssize_t count = PyTuple_Size(items);
    if (count < required || count > 256)
        return -1;
    for (Py_ssize_t i = 0; i < count; ++i) {
        Py_ssize_t len;
        if (PyBytes_AsStringAndSize(PyTuple_GetItem(items, i), &output[i], &len) < 0)
            return -1;
        if (len <= 0 || (size_t)len >= 131072U - *total ||
            memchr(output[i], '\0', (size_t)len) != NULL)
            return -1;
        *total += (size_t)len + 1U;
    }
    output[count] = NULL;
    return 0;
}

static PyObject *spawn(PyObject *self, PyObject *args)
{
    (void)self;
    PyObject *descriptors, *py_argv, *py_env, *result;
    char *argv[257], *environment[257], *profile_name, *returned;
    char command[134] = "stack ";
    Py_ssize_t profile_len;
    size_t total = 0;
    int original[N_FDS], fds[N_FDS], copies = 0, pidfd = -1;
    int error = 0;
    long pid;
    sigset_t all, prior;
    struct sigaction sigchld;
    struct statfs fs;
    struct clone_args placement = {0};

    if (!PyArg_ParseTuple(args, "O!O!O!y#O!", &PyTuple_Type, &descriptors,
                         &PyTuple_Type, &py_argv, &PyTuple_Type, &py_env,
                         &profile_name, &profile_len, &PyByteArray_Type, &result))
        return NULL;
    if (PyByteArray_Size(result) != 2 * (Py_ssize_t)sizeof(int) ||
        PyTuple_Size(descriptors) != N_FDS || profile_len < 1 || profile_len > 127 ||
        vector(py_argv, argv, &total, 1) < 0 || vector(py_env, environment, &total, 0) < 0)
        goto invalid;
    for (Py_ssize_t i = 0; i < profile_len; ++i) {
        unsigned char c = (unsigned char)profile_name[i];
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
              (c >= '0' && c <= '9') || c == '_' || c == '-' || c == '.'))
            goto invalid;
    }
    memcpy(command + 6, profile_name, (size_t)profile_len);
    for (int i = 0; i < N_FDS; ++i) {
        long value = PyLong_AsLong(PyTuple_GetItem(descriptors, i));
        if (value < 3 || value > INT_MAX)
            goto invalid;
        original[i] = (int)value;
        for (int j = 0; j < i; ++j)
            if (original[j] == original[i])
                goto invalid;
    }
    if (getuid() == 0 || getuid() != geteuid() || getgid() != getegid()) {
        error = EPERM;
        goto failed;
    }
    if (fstatfs(original[CGROUP], &fs) < 0) {
        error = errno;
        goto failed;
    }
    if (fs.f_type != CGROUP2_SUPER_MAGIC) {
        error = ENODEV;
        goto failed;
    }
    if (sigaction(SIGCHLD, NULL, &sigchld) < 0) {
        error = errno;
        goto failed;
    }
    if (sigchld.sa_handler == SIG_IGN || (sigchld.sa_flags & SA_NOCLDWAIT) != 0) {
        error = EINVAL;
        goto failed;
    }

    /* A pending Python signal must not hide a successful launch from the caller. */
    returned = PyByteArray_AsString(result);
    for (; copies < N_FDS; ++copies) {
        fds[copies] = fcntl(original[copies], F_DUPFD_CLOEXEC, 8);
        if (fds[copies] < 0) {
            error = errno;
            goto failed;
        }
    }
    if (sigfillset(&all) < 0 || sigprocmask(SIG_SETMASK, &all, &prior) < 0) {
        error = errno;
        goto failed;
    }
    placement.flags = CLONE_INTO_CGROUP | CLONE_PIDFD;
    placement.pidfd = (uintptr_t)&pidfd;
    placement.exit_signal = SIGCHLD;
    placement.cgroup = (uint64_t)fds[CGROUP];
    pid = syscall(SYS_clone3, &placement, sizeof(placement));
    if (pid == 0)
        run_child(fds, argv, environment, command, (size_t)profile_len + 6U);
    error = errno;
    /* Restoring a mask just returned by the kernel uses valid arguments. Preserve
     * the returned child handle even if delivery of a Python signal is pending. */
    (void)sigprocmask(SIG_SETMASK, &prior, NULL);
    for (int i = 0; i < copies; ++i)
        (void)close(fds[i]);
    copies = 0;
    if (pid < 0)
        goto failed;
    int child_pid = (int)pid;
    memcpy(returned, &child_pid, sizeof(child_pid));
    memcpy(returned + sizeof(child_pid), &pidfd, sizeof(pidfd));
    Py_RETURN_NONE;

invalid:
    PyErr_Clear();
    PyErr_SetString(PyExc_ValueError, "invalid native launch arguments");
    return NULL;

failed:
    for (int i = 0; i < copies; ++i)
        (void)close(fds[i]);
    errno = error;
    return PyErr_SetFromErrno(PyExc_OSError);
}

static PyObject *is_cgroup(PyObject *self, PyObject *value)
{
    (void)self;
    long fd = PyLong_AsLong(value);
    struct statfs fs;
    if (fd < 0 || fd > INT_MAX) {
        if (!PyErr_Occurred())
            PyErr_SetString(PyExc_ValueError, "invalid cgroup descriptor");
        return NULL;
    }
    if (fstatfs((int)fd, &fs) < 0)
        return PyErr_SetFromErrno(PyExc_OSError);
    return PyBool_FromLong(fs.f_type == CGROUP2_SUPER_MAGIC);
}

static PyMethodDef methods[] = {
    {"spawn", spawn, METH_VARARGS, "Launch one gated child into a caller-owned PID/pidfd holder."},
    {"is_cgroup", is_cgroup, METH_O, "Check a descriptor's filesystem type."},
    {NULL, NULL, 0, NULL},
};

static struct PyModuleDef module = {
    .m_base = PyModuleDef_HEAD_INIT,
    .m_name = "_launch",
    .m_size = 0,
    .m_methods = methods,
};

PyMODINIT_FUNC PyInit__launch(void)
{
    return PyModule_Create(&module);
}
