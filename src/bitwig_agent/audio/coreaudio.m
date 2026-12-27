#import <AudioToolbox/AudioToolbox.h>
#import <CoreAudio/AudioHardwareTapping.h>
#import <CoreAudio/CATapDescription.h>
#import <CoreAudio/CoreAudio.h>
#import <Foundation/Foundation.h>
#import <errno.h>
#import <fcntl.h>
#import <libproc.h>
#import <limits.h>
#import <poll.h>
#import <pthread.h>
#import <signal.h>
#import <stdatomic.h>
#import <stdbool.h>
#import <stdio.h>
#import <stdlib.h>
#import <string.h>
#import <sys/socket.h>
#import <sys/stat.h>
#import <sys/un.h>
#import <time.h>
#import <unistd.h>

enum {
    PREPARE_CANCEL_GRACE_MS = 500,
};

typedef enum {
    PREPARE_RUNNING = 0,
    PREPARE_READY = 1,
    PREPARE_FAILED = 2,
} PrepareState;

typedef struct {
    pid_t host, engine;
    AudioObjectID process, tap;
    CATapMuteBehavior mute;
} Route;

typedef struct {
    int *fd;
    const char *sockPath;
    char pidPath[PATH_MAX];
    bool hasPidFile;
} Endpoint;

static void closeEndpoint(Endpoint *endpoint) {
    if (endpoint && endpoint->fd && *endpoint->fd >= 0) {
        unlink(endpoint->sockPath);
        if (endpoint->hasPidFile) {
            unlink(endpoint->pidPath);
            endpoint->hasPidFile = false;
        }
        close(*endpoint->fd);
        *endpoint->fd = -1;
    }
}

static bool get(AudioObjectID object, AudioObjectPropertySelector key, void *out, UInt32 size) {
    AudioObjectPropertyAddress address = {key, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain};
    UInt32 bytes = size;
    return !AudioObjectGetPropertyData(object, &address, 0, NULL, &bytes, out) && bytes == size;
}

static bool childOfHost(pid_t host, pid_t pid) {
    struct proc_bsdinfo info;
    char studio[PROC_PIDPATHINFO_MAXSIZE], engine[PROC_PIDPATHINFO_MAXSIZE];
    if (proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, &info, sizeof(info)) != sizeof(info) ||
        info.pbi_ppid != (uint32_t)host || info.pbi_uid != getuid() ||
        !proc_pidpath(host, studio, sizeof(studio)) || !proc_pidpath(pid, engine, sizeof(engine)))
        return false;
    NSString *app = @(studio);
    return [app hasSuffix:@".app/Contents/MacOS/BitwigStudio"] &&
           [@(engine) hasPrefix:[app.stringByDeletingLastPathComponent stringByAppendingString:@"/Bitwig Audio Engine "]] &&
           [@(engine).lastPathComponent hasPrefix:@"BitwigAudioEngine-"];
}

static bool engineProcess(AudioObjectID process, pid_t host, pid_t *pid) {
    UInt32 running = 0;
    CFStringRef bundle = NULL;
    if (!get(process, kAudioProcessPropertyPID, pid, sizeof(*pid)) || !childOfHost(host, *pid) ||
        !get(process, kAudioProcessPropertyIsRunningOutput, &running, sizeof(running)) || !running ||
        !get(process, kAudioProcessPropertyBundleID, &bundle, sizeof(bundle)))
        return false;
    return [CFBridgingRelease(bundle) isEqual:@"com.bitwig.studio.engine"];
}

static bool stereoOutput(AudioObjectID process) {
    AudioObjectID devices[2];
    AudioObjectPropertyAddress address = {kAudioProcessPropertyDevices, kAudioObjectPropertyScopeOutput, 0};
    UInt32 size = sizeof(devices);
    if (AudioObjectGetPropertyData(process, &address, 0, NULL, &size, devices) || size != sizeof(AudioObjectID))
        return false;
    AudioBufferList config;
    address.mSelector = kAudioDevicePropertyStreamConfiguration;
    size = sizeof(config);
    return !AudioObjectGetPropertyData(devices[0], &address, 0, NULL, &size, &config) &&
           config.mNumberBuffers == 1 && config.mBuffers[0].mNumberChannels == 2;
}

static bool findEngine(Route *route) {
    AudioObjectID processes[2048];
    AudioObjectPropertyAddress address = {kAudioHardwarePropertyProcessObjectList, kAudioObjectPropertyScopeGlobal, 0};
    UInt32 bytes = sizeof(processes);
    if (AudioObjectGetPropertyData(kAudioObjectSystemObject, &address, 0, NULL, &bytes, processes))
        return false;
    for (size_t i = 0; i < bytes / sizeof(AudioObjectID); i++) {
        pid_t pid;
        if (engineProcess(processes[i], route->host, &pid)) {
            if (route->process)
                return false;
            route->process = processes[i];
            route->engine = pid;
        }
    }
    return route->process && stereoOutput(route->process);
}

static bool verified(Route route) {
    CFTypeRef value = NULL;
    Route current = {.host = route.host};
    if (!findEngine(&current) || current.engine != route.engine || current.process != route.process ||
        !get(route.tap, kAudioTapPropertyDescription, &value, sizeof(value)))
        return false;
    CATapDescription *description = CFBridgingRelease(value);
    return description.privateTap && !description.exclusive && description.muteBehavior == route.mute &&
           [description.processes isEqual:@[@(route.process)]];
}

static bool makeTap(Route *route) {
    if (!findEngine(route))
        return false;
    CATapDescription *tap = [[CATapDescription alloc] initStereoMixdownOfProcesses:@[@(route->process)]];
    tap.name = @"Bitwig Agent";
    tap.exclusive = NO;
    tap.privateTap = YES;
    tap.muteBehavior = route->mute;
    return !AudioHardwareCreateProcessTap(tap, &route->tap) && verified(*route);
}

typedef struct {
    AudioObjectID device;
    AudioDeviceIOProcID callback;
    ExtAudioFileRef file;
    AudioStreamBasicDescription format;
    atomic_bool ready, recording, failed;
    atomic_uint_fast64_t frames;
} Take;

typedef struct {
    Route route;
    Take take;
    char path[PATH_MAX];
    atomic_int state;
    atomic_bool cancel;
    int wakeWriteFd;
} PrepareJob;

static OSStatus record(AudioDeviceID device, const AudioTimeStamp *now, const AudioBufferList *input,
                       const AudioTimeStamp *when, AudioBufferList *output, const AudioTimeStamp *outTime, void *context) {
    (void)device;
    (void)now;
    (void)when;
    (void)output;
    (void)outTime;
    Take *take = context;
    UInt32 bytes = take->format.mBytesPerFrame;
    UInt32 channels = take->format.mFormatFlags & kAudioFormatFlagIsNonInterleaved ? 1 : 2;
    if (input->mNumberBuffers != 2 / channels) {
        take->failed = true;
        return noErr;
    }
    UInt32 frames = input->mBuffers[0].mDataByteSize / bytes;
    for (UInt32 i = 0; i < input->mNumberBuffers; i++) {
        AudioBuffer buffer = input->mBuffers[i];
        if (!buffer.mData || buffer.mNumberChannels != channels || buffer.mDataByteSize != frames * bytes) {
            take->failed = true;
            return noErr;
        }
    }
    if (frames && !take->failed) {
        take->ready = true;
        if (take->recording) {
            if (ExtAudioFileWriteAsync(take->file, frames, input))
                take->failed = true;
            else
                take->frames += frames;
        }
    }
    return noErr;
}

static bool prepare(Route route, Take *take, NSURL *url, atomic_bool *cancel) {
    CFStringRef uid = NULL;
    AudioStreamBasicDescription *format = &take->format;
    if (!get(route.tap, kAudioTapPropertyFormat, format, sizeof(*format)) ||
        format->mFormatID != kAudioFormatLinearPCM || format->mChannelsPerFrame != 2 ||
        !format->mBytesPerFrame || format->mSampleRate < 8000 || format->mSampleRate > 192000 ||
        !get(route.tap, kAudioTapPropertyUID, &uid, sizeof(uid)))
        return false;
    NSDictionary *aggregate = @{
        @kAudioAggregateDeviceUIDKey: NSUUID.UUID.UUIDString,
        @kAudioAggregateDeviceNameKey: @"Bitwig Agent",
        @kAudioAggregateDeviceIsPrivateKey: @YES,
        @kAudioAggregateDeviceTapAutoStartKey: @YES,
        @kAudioAggregateDeviceTapListKey: @[@{@kAudioSubTapUIDKey: CFBridgingRelease(uid)}]
    };
    AudioStreamBasicDescription wav = {
        .mSampleRate = format->mSampleRate, .mFormatID = kAudioFormatLinearPCM,
        .mFormatFlags = kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked,
        .mBytesPerPacket = 8, .mFramesPerPacket = 1, .mBytesPerFrame = 8, .mChannelsPerFrame = 2, .mBitsPerChannel = 32
    };
    if (AudioHardwareCreateAggregateDevice((__bridge CFDictionaryRef)aggregate, &take->device) ||
        ExtAudioFileCreateWithURL((__bridge CFURLRef)url, kAudioFileWAVEType, &wav, NULL, 0, &take->file) ||
        ExtAudioFileSetProperty(take->file, kExtAudioFileProperty_ClientDataFormat, sizeof(*format), format) ||
        ExtAudioFileWriteAsync(take->file, 0, NULL) ||
        AudioDeviceCreateIOProcID(take->device, record, take, &take->callback) ||
        AudioDeviceStart(take->device, take->callback))
        return false;
    for (int n = 0; n < 300 && !take->ready && !take->failed && (!cancel || !atomic_load(cancel)); n++)
        usleep(10000);
    return (!cancel || !atomic_load(cancel)) && take->ready && !take->failed && verified(route);
}

static bool finish(Take *take) {
    bool ok = true;
    take->recording = false;
    if (take->callback) {
        if (AudioDeviceStop(take->device, take->callback))
            ok = false;
        if (AudioDeviceDestroyIOProcID(take->device, take->callback))
            _exit(1);
    }
    if (take->file && ExtAudioFileDispose(take->file))
        ok = false;
    if (take->device && AudioHardwareDestroyAggregateDevice(take->device))
        ok = false;
    return ok && !take->failed && take->frames > 0;
}

static int64_t monotonicMs(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (int64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

static int pollMany(struct pollfd *items, nfds_t count, int timeoutMs) {
    int64_t deadline = monotonicMs() + timeoutMs;
    for (;;) {
        int remaining = timeoutMs;
        if (timeoutMs > 0) {
            int64_t left = deadline - monotonicMs();
            if (left <= 0)
                return 0;
            remaining = left > timeoutMs ? timeoutMs : (int)left;
        }
        int ret = poll(items, count, remaining);
        if (ret < 0 && errno == EINTR)
            continue;
        return ret;
    }
}

static int pollWait(struct pollfd *item, int timeoutMs) {
    return pollMany(item, 1, timeoutMs);
}

static bool recvAll(int fd, void *buf, size_t len) {
    unsigned char *cursor = buf;
    size_t remaining = len;
    while (remaining > 0) {
        ssize_t got = recv(fd, cursor, remaining, 0);
        if (got < 0) {
            if (errno == EINTR)
                continue;
            return false;
        }
        if (got == 0)
            return false;
        cursor += (size_t)got;
        remaining -= (size_t)got;
    }
    return true;
}

static bool writeAll(int fd, const char *data, size_t len) {
    while (len > 0) {
        ssize_t wrote = write(fd, data, len);
        if (wrote < 0) {
            if (errno == EINTR)
                continue;
            return false;
        }
        data += (size_t)wrote;
        len -= (size_t)wrote;
    }
    return true;
}

static char nextCommand(int fd, int seconds) {
    struct pollfd item = {.fd = fd, .events = POLLIN};
    char command;
    if (pollWait(&item, seconds * 1000) <= 0)
        return 0;
    ssize_t got;
    do {
        got = read(fd, &command, 1);
    } while (got < 0 && errno == EINTR);
    return got == 1 ? command : 0;
}

static void setNonBlockingCloexec(int fd) {
    int flags = fcntl(fd, F_GETFD);
    if (flags >= 0)
        fcntl(fd, F_SETFD, flags | FD_CLOEXEC);
    int status = fcntl(fd, F_GETFL);
    if (status >= 0)
        fcntl(fd, F_SETFL, status | O_NONBLOCK);
}

static void *prepareWorker(void *context) {
    PrepareJob *job = context;
    bool ok = false;
    @autoreleasepool {
        NSURL *url = [NSURL fileURLWithFileSystemRepresentation:job->path isDirectory:NO relativeToURL:nil];
        if (url)
            ok = prepare(job->route, &job->take, url, &job->cancel);
    }
    atomic_store(&job->state, ok ? PREPARE_READY : PREPARE_FAILED);
    char byte = 1;
    ssize_t ignored = write(job->wakeWriteFd, &byte, 1);
    (void)ignored;
    return NULL;
}

static void handleSideConnection(int listenFd, Route *route, Endpoint *endpoint) {
    int sideFd;
    do {
        sideFd = accept(listenFd, NULL, NULL);
    } while (sideFd < 0 && errno == EINTR);
    if (sideFd < 0)
        return;
    struct timeval timeout = {.tv_sec = 5};
    setsockopt(sideFd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));
    uid_t peer;
    gid_t group;
    pid_t host;
    if (getpeereid(sideFd, &peer, &group) || peer != getuid() ||
        !recvAll(sideFd, &host, sizeof(host)) || host != route->host) {
        close(sideFd);
        return;
    }
    char command = nextCommand(sideFd, 5);
    if (command == 'R' && route->tap) {
        closeEndpoint(endpoint);
        writeAll(sideFd, "restored\n", 9);
        close(sideFd);
        _exit(0);
    }
    if (command == 'S') {
        if (route->tap && verified(*route))
            dprintf(sideFd, "tap %d %d %d\n", route->host, route->engine, route->mute == CATapMuted);
        else
            dprintf(sideFd, "target_error\n");
    }
    close(sideFd);
}

static bool peerDisconnected(int fd) {
    char peek;
    ssize_t got;
    do {
        got = recv(fd, &peek, 1, MSG_PEEK | MSG_DONTWAIT);
    } while (got < 0 && errno == EINTR);
    return !(got < 0 && (errno == EAGAIN || errno == EWOULDBLOCK));
}

static int waitPrepare(int fd, Route *route, Endpoint *endpoint, PrepareJob *job, int wakeReadFd, bool *peerGone) {
    bool disconnected = false;
    int64_t graceDeadline = 0;
    for (;;) {
        @autoreleasepool {
            int state = atomic_load(&job->state);
            if (state != PREPARE_RUNNING) {
                *peerGone = disconnected;
                return state;
            }
            if (!childOfHost(route->host, route->engine)) {
                closeEndpoint(endpoint);
                close(fd);
                _exit(0);
            }
            int waitMs = 1000;
            if (disconnected) {
                int64_t left = graceDeadline - monotonicMs();
                if (left <= 0) {
                    closeEndpoint(endpoint);
                    close(fd);
                    _exit(0);
                }
                waitMs = left < waitMs ? (int)left : waitMs;
            }
            struct pollfd fds[3] = {
                {.fd = wakeReadFd, .events = POLLIN},
                {.fd = disconnected ? -1 : fd, .events = POLLIN},
                {.fd = (endpoint && endpoint->fd) ? *endpoint->fd : -1, .events = POLLIN},
            };
            int ready = pollMany(fds, 3, waitMs);
            if (ready < 0) {
                closeEndpoint(endpoint);
                close(fd);
                _exit(0);
            }
            if (fds[2].revents & POLLIN)
                handleSideConnection(fds[2].fd, route, endpoint);
            if (!disconnected && (fds[1].revents & (POLLIN | POLLHUP | POLLERR | POLLNVAL))) {
                if ((fds[1].revents & (POLLHUP | POLLERR | POLLNVAL)) || peerDisconnected(fd)) {
                    disconnected = true;
                    atomic_store(&job->cancel, true);
                    graceDeadline = monotonicMs() + PREPARE_CANCEL_GRACE_MS;
                }
            }
        }
    }
}

static char waitCaptureCommand(int fd, Route *route, Endpoint *endpoint, int seconds) {
    int64_t deadline = monotonicMs() + (int64_t)seconds * 1000;
    for (;;) {
        @autoreleasepool {
            if (!childOfHost(route->host, route->engine)) {
                closeEndpoint(endpoint);
                close(fd);
                _exit(0);
            }
            int64_t left = deadline - monotonicMs();
            if (left <= 0)
                return 0;
            int waitMs = left > 1000 ? 1000 : (int)left;
            struct pollfd fds[2] = {
                {.fd = fd, .events = POLLIN},
                {.fd = (endpoint && endpoint->fd) ? *endpoint->fd : -1, .events = POLLIN},
            };
            int ready = pollMany(fds, 2, waitMs);
            if (ready < 0)
                return 0;
            if (fds[1].revents & POLLIN)
                handleSideConnection(fds[1].fd, route, endpoint);
            if (fds[0].revents & (POLLIN | POLLHUP | POLLERR | POLLNVAL)) {
                char command;
                ssize_t got;
                do {
                    got = read(fd, &command, 1);
                } while (got < 0 && errno == EINTR);
                return got == 1 ? command : 0;
            }
        }
    }
}

static void capture(int fd, Route *route, Endpoint *endpoint) {
    char path[PATH_MAX];
    uint32_t length;
    if (!recvAll(fd, &length, sizeof(length)) ||
        !length || length >= sizeof(path) || !recvAll(fd, path, length))
        return;
    path[length] = 0;
    if (!verified(*route)) {
        dprintf(fd, "capture_error\n");
        return;
    }
    int wakePipe[2];
    if (pipe(wakePipe)) {
        dprintf(fd, "capture_error\n");
        return;
    }
    setNonBlockingCloexec(wakePipe[0]);
    setNonBlockingCloexec(wakePipe[1]);
    PrepareJob *job = calloc(1, sizeof(*job));
    if (!job) {
        close(wakePipe[0]);
        close(wakePipe[1]);
        dprintf(fd, "capture_error\n");
        return;
    }
    job->route = *route;
    memcpy(job->path, path, length + 1);
    atomic_init(&job->take.ready, false);
    atomic_init(&job->take.recording, false);
    atomic_init(&job->take.failed, false);
    atomic_init(&job->take.frames, 0);
    atomic_init(&job->state, PREPARE_RUNNING);
    atomic_init(&job->cancel, false);
    job->wakeWriteFd = wakePipe[1];
    pthread_t thread;
    if (pthread_create(&thread, NULL, prepareWorker, job)) {
        close(wakePipe[0]);
        close(wakePipe[1]);
        free(job);
        dprintf(fd, "capture_error\n");
        return;
    }
    bool peerGone = false;
    int state = waitPrepare(fd, route, endpoint, job, wakePipe[0], &peerGone);
    pthread_join(thread, NULL);
    close(wakePipe[0]);
    close(wakePipe[1]);
    bool done = false;
    if (state == PREPARE_READY && !peerGone) {
        if (dprintf(fd, "ready %.0f\n", job->take.format.mSampleRate) > 0 &&
            waitCaptureCommand(fd, route, endpoint, 120) == 'G' && verified(*route)) {
            job->take.recording = true;
            if (dprintf(fd, "recording\n") > 0)
                done = waitCaptureCommand(fd, route, endpoint, 2000) == 'F';
        }
    }
    bool ok = finish(&job->take);
    free(job);
    if (!peerGone)
        dprintf(fd, "%s\n", done && ok && verified(*route) ? "done" : "capture_error");
}

static bool serve(int fd, Route *route, Endpoint *endpoint) {
    struct timeval timeout = {.tv_sec = 5};
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));
    uid_t peer;
    gid_t group;
    if (getpeereid(fd, &peer, &group) || peer != getuid())
        return true;
    pid_t host;
    if (!recvAll(fd, &host, sizeof(host)) || host != route->host)
        return route->tap != 0;
    char command = nextCommand(fd, 5);
    if (command == 'R' && route->tap) {
        bool ok = !AudioHardwareDestroyProcessTap(route->tap);
        if (ok) {
            route->tap = 0;
            closeEndpoint(endpoint);
        }
        dprintf(fd, "%s\n", ok ? "restored" : "restore_error");
        return false;
    }
    bool existing = route->tap != 0;
    if (command != 'S' || !(existing ? verified(*route) : makeTap(route))) {
        dprintf(fd, "target_error\n");
        return existing;
    }
    if (dprintf(fd, "tap %d %d %d\n", route->host, route->engine, route->mute == CATapMuted) <= 0)
        return existing;
    char action = nextCommand(fd, 5);
    if (action == 'P')
        capture(fd, route, endpoint);
    if (action == 'A')
        return dprintf(fd, "active\n") > 0;
    return existing;
}

static void writePidFile(Endpoint *endpoint) {
    int n = snprintf(endpoint->pidPath, sizeof(endpoint->pidPath), "%s.pid", endpoint->sockPath);
    if (n <= 0 || (size_t)n >= sizeof(endpoint->pidPath))
        return;
    char tmpPath[PATH_MAX];
    int tn = snprintf(tmpPath, sizeof(tmpPath), "%s.tmp.%d", endpoint->pidPath, (int)getpid());
    if (tn <= 0 || (size_t)tn >= sizeof(tmpPath))
        return;
    int fd = open(tmpPath, O_WRONLY | O_CREAT | O_TRUNC, 0600);
    if (fd < 0)
        return;
    int written = dprintf(fd, "%d\n", (int)getpid());
    int closed = close(fd);
    if (written <= 0 || closed != 0 || rename(tmpPath, endpoint->pidPath) != 0) {
        unlink(tmpPath);
        return;
    }
    endpoint->hasPidFile = true;
}

static int listenLocal(const char *path, Endpoint *endpoint, bool persistent) {
    struct sockaddr_un address = {.sun_family = AF_UNIX};
    if (strlcpy(address.sun_path, path, sizeof(address.sun_path)) >= sizeof(address.sun_path))
        return -1;
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    umask(0077);
    if (fd < 0)
        return -1;
    if (bind(fd, (struct sockaddr *)&address, sizeof(address))) {
        close(fd);
        return -1;
    }
    endpoint->sockPath = path;
    endpoint->hasPidFile = false;
    if (persistent)
        writePidFile(endpoint);
    if (listen(fd, 4)) {
        unlink(path);
        if (endpoint->hasPidFile) {
            unlink(endpoint->pidPath);
            endpoint->hasPidFile = false;
        }
        close(fd);
        return -1;
    }
    return fd;
}

int main(int argc, char **argv) {
    if (argc != 4 || atoi(argv[1]) <= 1)
        return 1;
    signal(SIGPIPE, SIG_IGN);
    bool persistent = !strcmp(argv[2], "silent");
    Route route = {.host = atoi(argv[1]), .mute = persistent ? CATapMuted : CATapUnmuted};
    struct pollfd listener = {.fd = -1, .events = POLLIN};
    Endpoint endpoint = {.fd = &listener.fd, .sockPath = argv[3]};
    listener.fd = listenLocal(argv[3], &endpoint, persistent);
    if (listener.fd < 0)
        return 1;
    do {
        @autoreleasepool {
            int available = pollWait(&listener, route.tap ? 1000 : 10000);
            if (available < 0 || (!available && !route.tap))
                break;
            if (available > 0) {
                int fd;
                do {
                    fd = accept(listener.fd, NULL, NULL);
                } while (fd < 0 && errno == EINTR);
                if (fd < 0)
                    break;
                if (!persistent)
                    closeEndpoint(&endpoint);
                bool keep = serve(fd, &route, &endpoint);
                close(fd);
                if (!keep)
                    break;
            }
            if (!route.tap || !childOfHost(route.host, route.engine))
                break;
        }
    } while (persistent);
    closeEndpoint(&endpoint);
    if (route.tap)
        AudioHardwareDestroyProcessTap(route.tap);
    return 0;
}
