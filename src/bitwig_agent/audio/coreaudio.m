#import <AudioToolbox/AudioToolbox.h>
#import <CoreAudio/CATapDescription.h>
#import <CoreAudio/CoreAudio.h>
#import <CoreAudio/AudioHardwareTapping.h>
#import <Foundation/Foundation.h>
#import <errno.h>
#import <libproc.h>
#import <poll.h>
#import <stdatomic.h>
#import <sys/socket.h>
#import <sys/stat.h>
#import <sys/un.h>
#import <time.h>

typedef struct {
    pid_t host, engine;
    AudioObjectID process, tap;
    CATapMuteBehavior mute;
} Route;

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

static OSStatus record(AudioDeviceID device, const AudioTimeStamp *now, const AudioBufferList *input,
                       const AudioTimeStamp *when, AudioBufferList *output, const AudioTimeStamp *outTime, void *context) {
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

static bool prepare(Route route, Take *take, NSURL *url) {
    CFStringRef uid;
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
    for (int n = 0; n < 300 && !take->ready && !take->failed; n++)
        usleep(10000);
    return take->ready && !take->failed && verified(route);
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

static int pollWait(struct pollfd *item, int timeoutMs) {
    int64_t deadline = monotonicMs() + timeoutMs;
    for (;;) {
        int remaining = timeoutMs;
        if (timeoutMs > 0) {
            int64_t left = deadline - monotonicMs();
            if (left <= 0)
                return 0;
            remaining = left > timeoutMs ? timeoutMs : (int)left;
        }
        int ret = poll(item, 1, remaining);
        if (ret < 0 && errno == EINTR)
            continue;
        return ret;
    }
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

static void capture(int fd, Route route) {
    char path[PATH_MAX];
    uint32_t length;
    if (recv(fd, &length, sizeof(length), MSG_WAITALL) != sizeof(length) ||
        !length || length >= sizeof(path) || recv(fd, path, length, MSG_WAITALL) != length)
        return;
    path[length] = 0;
    NSURL *url = [NSURL fileURLWithFileSystemRepresentation:path isDirectory:NO relativeToURL:nil];
    Take take = {0};
    bool done = false;
    if (verified(route) && prepare(route, &take, url)) {
        dprintf(fd, "ready %.0f\n", take.format.mSampleRate);
        if (nextCommand(fd, 120) == 'G' && verified(route)) {
            take.recording = true;
            dprintf(fd, "recording\n");
            done = nextCommand(fd, 2000) == 'F';
        }
    }
    bool ok = finish(&take);
    dprintf(fd, "%s\n", done && ok && verified(route) ? "done" : "capture_error");
}

static bool serve(int fd, Route *route) {
    struct timeval timeout = {.tv_sec = 5};
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));
    uid_t peer;
    gid_t group;
    if (getpeereid(fd, &peer, &group) || peer != getuid())
        return true;
    pid_t host;
    if (recv(fd, &host, sizeof(host), MSG_WAITALL) != sizeof(host) || host != route->host)
        return route->tap != 0;
    char command = nextCommand(fd, 5);
    if (command == 'R' && route->tap) {
        bool ok = !AudioHardwareDestroyProcessTap(route->tap);
        route->tap = 0;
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
        capture(fd, *route);
    if (action == 'A')
        return dprintf(fd, "active\n") > 0;
    return existing;
}

static int listenLocal(const char *path) {
    struct sockaddr_un address = {.sun_family = AF_UNIX};
    if (strlcpy(address.sun_path, path, sizeof(address.sun_path)) >= sizeof(address.sun_path))
        return -1;
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    umask(0077);
    if (fd < 0 || bind(fd, (struct sockaddr *)&address, sizeof(address)) || listen(fd, 1))
        return -1;
    return fd;
}

int main(int argc, char **argv) {
    if (argc != 4 || atoi(argv[1]) <= 1)
        return 1;
    signal(SIGPIPE, SIG_IGN);
    bool persistent = !strcmp(argv[2], "silent");
    Route route = {.host = atoi(argv[1]), .mute = persistent ? CATapMuted : CATapUnmuted};
    struct pollfd listener = {.fd = listenLocal(argv[3]), .events = POLLIN};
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
                bool keep = serve(fd, &route);
                close(fd);
                if (!keep)
                    break;
            }
            if (!route.tap || !childOfHost(route.host, route.engine))
                break;
        }
    } while (persistent);
    close(listener.fd);
    if (route.tap)
        AudioHardwareDestroyProcessTap(route.tap);
    return 0;
}
