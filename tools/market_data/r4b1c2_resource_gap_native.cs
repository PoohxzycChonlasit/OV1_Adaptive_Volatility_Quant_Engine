using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;

// Windows-only process lifetime evidence for OV1 R4B1C2 resource measurements.
// The root is created suspended, placed in a kill-on-close Job Object, tracked,
// and only then resumed. Job notifications close the polling gap for short-lived
// descendants; cumulative Job accounting remains the fail-closed completeness check.
public static class Ov1R4B1C2Native
{
    const uint PROCESS_QUERY_INFORMATION = 0x0400;
    const uint PROCESS_VM_READ = 0x0010;
    const uint SYNCHRONIZE = 0x00100000;
    const uint CREATE_SUSPENDED = 0x00000004;
    const uint CREATE_NO_WINDOW = 0x08000000;
    const uint STARTF_USESTDHANDLES = 0x00000100;
    const uint JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000;
    const int JobObjectBasicAccountingInformation = 1;
    const int JobObjectBasicProcessIdList = 3;
    const int JobObjectExtendedLimitInformation = 9;
    const int JobObjectAssociateCompletionPortInformation = 7;
    const uint JOB_OBJECT_MSG_ACTIVE_PROCESS_ZERO = 4;
    const uint JOB_OBJECT_MSG_NEW_PROCESS = 6;
    const uint JOB_OBJECT_MSG_EXIT_PROCESS = 7;
    const uint JOB_OBJECT_MSG_ABNORMAL_EXIT_PROCESS = 8;
    const uint ERROR_MORE_DATA = 234;
    const uint WAIT_TIMEOUT = 258;
    const uint STILL_ACTIVE = 259;
    static readonly UIntPtr JOB_COMPLETION_KEY = new UIntPtr(1);

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct STARTUPINFO
    {
        public uint cb;
        public string lpReserved;
        public string lpDesktop;
        public string lpTitle;
        public uint dwX, dwY, dwXSize, dwYSize, dwXCountChars, dwYCountChars;
        public uint dwFillAttribute, dwFlags;
        public ushort wShowWindow, cbReserved2;
        public IntPtr lpReserved2, hStdInput, hStdOutput, hStdError;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct PROCESS_INFORMATION
    {
        public IntPtr hProcess, hThread;
        public uint dwProcessId, dwThreadId;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct SECURITY_ATTRIBUTES
    {
        public int nLength;
        public IntPtr lpSecurityDescriptor;
        [MarshalAs(UnmanagedType.Bool)] public bool bInheritHandle;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct JOBOBJECT_BASIC_LIMIT_INFORMATION
    {
        public long PerProcessUserTimeLimit, PerJobUserTimeLimit;
        public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize, MaximumWorkingSetSize;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass, SchedulingClass;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct IO_COUNTERS
    {
        public ulong ReadOperationCount, WriteOperationCount, OtherOperationCount;
        public ulong ReadTransferCount, WriteTransferCount, OtherTransferCount;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    {
        public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
        public IO_COUNTERS IoInfo;
        public UIntPtr ProcessMemoryLimit, JobMemoryLimit, PeakProcessMemoryUsed, PeakJobMemoryUsed;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct JOBOBJECT_ASSOCIATE_COMPLETION_PORT
    {
        public IntPtr CompletionKey;
        public IntPtr CompletionPort;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
    {
        public long TotalUserTime, TotalKernelTime, ThisPeriodTotalUserTime, ThisPeriodTotalKernelTime;
        public uint TotalPageFaultCount, TotalProcesses, ActiveProcesses, TotalTerminatedProcesses;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct PROCESS_MEMORY_COUNTERS_EX
    {
        public uint cb, PageFaultCount;
        public UIntPtr PeakWorkingSetSize, WorkingSetSize;
        public UIntPtr QuotaPeakPagedPoolUsage, QuotaPagedPoolUsage;
        public UIntPtr QuotaPeakNonPagedPoolUsage, QuotaNonPagedPoolUsage;
        public UIntPtr PagefileUsage, PeakPagefileUsage, PrivateUsage;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct PROCESS_IO_COUNTERS
    {
        public ulong ReadOperationCount, WriteOperationCount, OtherOperationCount;
        public ulong ReadTransferCount, WriteTransferCount, OtherTransferCount;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct FILETIME
    {
        public uint dwLowDateTime, dwHighDateTime;
        public ulong Value { get { return ((ulong)dwHighDateTime << 32) | dwLowDateTime; } }
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct PROCESSENTRY32
    {
        public uint dwSize, cntUsage, th32ProcessID;
        public IntPtr th32DefaultHeapID;
        public uint th32ModuleID, cntThreads, th32ParentProcessID;
        public int pcPriClassBase;
        public uint dwFlags;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] public string szExeFile;
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern IntPtr CreateJobObjectW(IntPtr security, string name);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool SetInformationJobObject(IntPtr job, int infoClass, IntPtr info, uint length);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool QueryInformationJobObject(IntPtr job, int infoClass, IntPtr info, uint length, out uint returned);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern IntPtr CreateIoCompletionPort(IntPtr file, IntPtr existingPort, UIntPtr completionKey, uint threads);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool GetQueuedCompletionStatus(IntPtr port, out uint bytes, out UIntPtr completionKey,
        out IntPtr overlapped, uint milliseconds);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern IntPtr CreateFileW(string name, uint access, uint share, ref SECURITY_ATTRIBUTES security,
        uint creation, uint flags, IntPtr template);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool CreateProcessW(string app, StringBuilder command, IntPtr processAttributes,
        IntPtr threadAttributes, bool inheritHandles, uint flags, IntPtr environment, string cwd,
        ref STARTUPINFO startup, out PROCESS_INFORMATION process);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern uint ResumeThread(IntPtr thread);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool TerminateJobObject(IntPtr job, uint exitCode);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool GetProcessTimes(IntPtr process, out FILETIME creation, out FILETIME exit,
        out FILETIME kernel, out FILETIME user);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern IntPtr OpenProcess(uint access, bool inherit, uint pid);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool GetExitCodeProcess(IntPtr process, out uint exitCode);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern uint WaitForSingleObject(IntPtr handle, uint milliseconds);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern IntPtr GetStdHandle(int id);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern IntPtr GetCurrentProcess();
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool DuplicateHandle(IntPtr sourceProcess, IntPtr sourceHandle, IntPtr targetProcess,
        out IntPtr targetHandle, uint access, bool inherit, uint options);
    [DllImport("psapi.dll", SetLastError = true)]
    static extern bool GetProcessMemoryInfo(IntPtr process, out PROCESS_MEMORY_COUNTERS_EX counters, uint size);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool GetProcessIoCounters(IntPtr process, out PROCESS_IO_COUNTERS counters);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern IntPtr CreateToolhelp32Snapshot(uint flags, uint pid);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool Process32FirstW(IntPtr snapshot, ref PROCESSENTRY32 entry);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool Process32NextW(IntPtr snapshot, ref PROCESSENTRY32 entry);

    static Exception LastError(string operation)
    {
        int error = Marshal.GetLastWin32Error();
        return new Win32Exception(error, operation + " failed with Win32 " + error);
    }

    sealed class TrackedProcess
    {
        public IntPtr Handle;
        public uint Pid, ParentPid;
        public ulong CreationFiletime, ExitFiletime;
        public ulong CurrentWorkingSet, PeakWorkingSet;
        public ulong ReadOperations, WriteOperations, OtherOperations;
        public ulong ReadTransferBytes, WriteTransferBytes, OtherTransferBytes;
        public uint? ExitCode;
        public string FirstObservedPhase, LastObservedPhase;
        public bool MetricsComplete;
    }

    public sealed class ProcessSample
    {
        public uint pid { get; set; }
        public uint parent_pid { get; set; }
        public ulong creation_filetime { get; set; }
        public string creation_utc { get; set; }
        public ulong exit_filetime { get; set; }
        public string exit_utc { get; set; }
        public ulong current_working_set_bytes { get; set; }
        public ulong os_lifetime_peak_working_set_bytes { get; set; }
        public ulong read_operations { get; set; }
        public ulong write_operations { get; set; }
        public ulong other_operations { get; set; }
        public ulong read_transfer_bytes { get; set; }
        public ulong write_transfer_bytes { get; set; }
        public ulong other_transfer_bytes { get; set; }
        public uint? exit_code { get; set; }
        public string first_observed_phase { get; set; }
        public string last_observed_phase { get; set; }
        public bool metrics_complete { get; set; }
    }

    public sealed class SnapshotResult
    {
        public ProcessSample[] processes { get; set; }
        public uint job_total_processes { get; set; }
        public uint job_active_processes { get; set; }
        public uint job_terminated_processes { get; set; }
        public ulong sampled_tree_current_working_set_bytes { get; set; }
        public ulong conservative_lifetime_peak_sum_bytes { get; set; }
        public uint job_new_process_notifications { get; set; }
        public uint job_exit_process_notifications { get; set; }
        public bool complete { get; set; }
    }

    public static void AssertProcessAccounting(uint jobTotal, int trackedUnique, uint jobActive, int listedActive)
    {
        if (jobTotal != checked((uint)trackedUnique))
            throw new InvalidOperationException("Job Object saw an untracked process: total=" + jobTotal + " tracked=" + trackedUnique);
        if (jobActive != checked((uint)listedActive))
            throw new InvalidOperationException("Job Object active process list/accounting disagree: active=" + jobActive + " listed=" + listedActive);
    }

    public static void AssertProcessCreationIdentity(ulong retainedCreationFiletime, ulong observedCreationFiletime)
    {
        if (retainedCreationFiletime == 0 || observedCreationFiletime == 0 ||
            retainedCreationFiletime != observedCreationFiletime)
            throw new InvalidOperationException("PID creation identity changed or was reused");
    }

    public sealed class Supervisor : IDisposable
    {
        readonly IntPtr _job;
        readonly IntPtr _completionPort;
        readonly uint _rootPid;
        readonly Dictionary<uint, TrackedProcess> _tracked = new Dictionary<uint, TrackedProcess>();
        readonly object _gate = new object();
        readonly System.Threading.AutoResetEvent _notificationObserved = new System.Threading.AutoResetEvent(false);
        readonly System.Threading.Thread _notificationThread;
        volatile bool _stopping;
        Exception _notificationFailure;
        uint _newProcessNotifications, _exitProcessNotifications;
        string _lastObservedPhase = "CHILD_START";
        bool _disposed;

        internal Supervisor(IntPtr job, IntPtr completionPort, uint rootPid, uint rootParentPid)
        {
            _job = job;
            _completionPort = completionPort;
            _rootPid = rootPid;
            try
            {
                OpenAndTrack(rootPid, rootParentPid, "CHILD_START");
                _notificationThread = new System.Threading.Thread(NotificationLoop);
                _notificationThread.IsBackground = true;
                _notificationThread.Name = "ov1-r4b1c2-job-notifications";
                _notificationThread.Start();
            }
            catch
            {
                lock (_gate)
                    foreach (TrackedProcess item in _tracked.Values) CloseHandle(item.Handle);
                throw;
            }
        }

        public uint RootPid { get { return _rootPid; } }
        public ulong RootCreationFiletime { get { return _tracked[_rootPid].CreationFiletime; } }
        public bool IsComplete { get { return !IsActive(_tracked[_rootPid].Handle); } }

        static bool IsActive(IntPtr processHandle)
        {
            uint state = WaitForSingleObject(processHandle, 0);
            if (state == WAIT_TIMEOUT) return true;
            if (state == 0) return false;
            throw LastError("WaitForSingleObject process state");
        }

        static DateTime UtcFromFiletime(ulong value)
        {
            return DateTime.FromFileTimeUtc(unchecked((long)value));
        }

        static Dictionary<uint, uint> ParentMap()
        {
            Dictionary<uint, uint> result = new Dictionary<uint, uint>();
            IntPtr snap = CreateToolhelp32Snapshot(2, 0);
            if (snap == new IntPtr(-1)) throw LastError("CreateToolhelp32Snapshot");
            try
            {
                PROCESSENTRY32 entry = new PROCESSENTRY32();
                entry.dwSize = (uint)Marshal.SizeOf(typeof(PROCESSENTRY32));
                if (!Process32FirstW(snap, ref entry)) throw LastError("Process32FirstW");
                do { result[entry.th32ProcessID] = entry.th32ParentProcessID; }
                while (Process32NextW(snap, ref entry));
                return result;
            }
            finally { CloseHandle(snap); }
        }

        static uint[] JobPids(IntPtr job)
        {
            int capacity = 64;
            while (capacity <= 16384)
            {
                int headerBytes = 2 * sizeof(uint);
                int pidOffset = (headerBytes + IntPtr.Size - 1) / IntPtr.Size * IntPtr.Size;
                int bytes = checked(pidOffset + capacity * IntPtr.Size);
                IntPtr buffer = Marshal.AllocHGlobal(bytes);
                try
                {
                    uint returned;
                    if (!QueryInformationJobObject(job, JobObjectBasicProcessIdList, buffer, (uint)bytes, out returned))
                    {
                        int error = Marshal.GetLastWin32Error();
                        if (error == ERROR_MORE_DATA) { capacity *= 2; continue; }
                        throw new Win32Exception(error, "QueryInformationJobObject process list");
                    }
                    ulong count = unchecked((uint)Marshal.ReadInt32(buffer, sizeof(uint)));
                    if (count > (ulong)capacity) { capacity = checked((int)count); continue; }
                    uint[] pids = new uint[checked((int)count)];
                    for (int i = 0; i < pids.Length; i++)
                    {
                        long raw = IntPtr.Size == 8
                            ? Marshal.ReadInt64(buffer, pidOffset + i * IntPtr.Size)
                            : Marshal.ReadInt32(buffer, pidOffset + i * IntPtr.Size);
                        pids[i] = checked((uint)raw);
                    }
                    return pids;
                }
                finally { Marshal.FreeHGlobal(buffer); }
            }
            throw new InvalidOperationException("Job Object process list exceeded supported capacity; last capacity=" + capacity);
        }

        static JOBOBJECT_BASIC_ACCOUNTING_INFORMATION Accounting(IntPtr job)
        {
            IntPtr buffer = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(JOBOBJECT_BASIC_ACCOUNTING_INFORMATION)));
            try
            {
                uint returned;
                if (!QueryInformationJobObject(job, JobObjectBasicAccountingInformation, buffer,
                    (uint)Marshal.SizeOf(typeof(JOBOBJECT_BASIC_ACCOUNTING_INFORMATION)), out returned))
                    throw LastError("QueryInformationJobObject accounting");
                return (JOBOBJECT_BASIC_ACCOUNTING_INFORMATION)Marshal.PtrToStructure(
                    buffer, typeof(JOBOBJECT_BASIC_ACCOUNTING_INFORMATION));
            }
            finally { Marshal.FreeHGlobal(buffer); }
        }

        void SetNotificationFailure(Exception error)
        {
            if (_notificationFailure == null) _notificationFailure = error;
            _notificationObserved.Set();
        }

        void TrackNotificationProcess(uint pid)
        {
            lock (_gate)
            {
                if (_notificationFailure != null) return;
                uint[] activePids = JobPids(_job);
                if (!activePids.Contains(pid))
                    throw new InvalidOperationException("Job Object NEW_PROCESS notification arrived after PID " + pid +
                        " left the active list; lifetime metrics cannot be authenticated.");
                TrackedProcess existing;
                if (_tracked.TryGetValue(pid, out existing))
                {
                    if (IsActive(existing.Handle))
                        AssertProcessCreationIdentity(existing.CreationFiletime, CurrentCreationFiletime(pid));
                    return;
                }
                Dictionary<uint, uint> parents = ParentMap();
                uint parent;
                if (!parents.TryGetValue(pid, out parent))
                    throw new InvalidOperationException("Cannot establish parent PID for Job Object notification member " + pid);
                OpenAndTrack(pid, parent, _lastObservedPhase);
            }
        }

        void RecordNotification(uint message, IntPtr processValue)
        {
            if (message == JOB_OBJECT_MSG_NEW_PROCESS)
            {
                uint pid = unchecked((uint)processValue.ToInt64());
                TrackNotificationProcess(pid);
                lock (_gate) _newProcessNotifications++;
            }
            else if (message == JOB_OBJECT_MSG_EXIT_PROCESS || message == JOB_OBJECT_MSG_ABNORMAL_EXIT_PROCESS)
            {
                uint pid = unchecked((uint)processValue.ToInt64());
                lock (_gate)
                {
                    TrackedProcess item;
                    if (!_tracked.TryGetValue(pid, out item))
                        throw new InvalidOperationException("Job Object exit notification has no retained creation identity for PID " + pid);
                    UpdateMetrics(item);
                    _exitProcessNotifications++;
                }
            }
            _notificationObserved.Set();
        }

        void NotificationLoop()
        {
            while (!_stopping)
            {
                uint bytes;
                UIntPtr key;
                IntPtr processValue;
                bool received = GetQueuedCompletionStatus(_completionPort, out bytes, out key,
                    out processValue, 50);
                if (!received)
                {
                    int error = Marshal.GetLastWin32Error();
                    if (error == WAIT_TIMEOUT) continue;
                    lock (_gate) SetNotificationFailure(new Win32Exception(error,
                        "GetQueuedCompletionStatus for Job Object notifications"));
                    return;
                }
                if (key == UIntPtr.Zero && processValue == IntPtr.Zero) continue;
                try
                {
                    if (key != JOB_COMPLETION_KEY)
                        throw new InvalidOperationException("Unexpected Job Object completion key.");
                    if (bytes != JOB_OBJECT_MSG_ACTIVE_PROCESS_ZERO)
                        RecordNotification(bytes, processValue);
                    else
                        _notificationObserved.Set();
                }
                catch (Exception error)
                {
                    lock (_gate) SetNotificationFailure(error);
                    return;
                }
            }
        }

        TrackedProcess OpenAndTrack(uint pid, uint parent, string phase)
        {
            IntPtr handle = OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ | SYNCHRONIZE, false, pid);
            if (handle == IntPtr.Zero) throw LastError("OpenProcess for Job Object member PID " + pid);
            FILETIME created, exited, kernel, user;
            if (!GetProcessTimes(handle, out created, out exited, out kernel, out user))
            {
                CloseHandle(handle);
                throw LastError("GetProcessTimes for Job Object member PID " + pid);
            }
            TrackedProcess item = new TrackedProcess();
            item.Handle = handle;
            item.Pid = pid;
            item.ParentPid = parent;
            item.CreationFiletime = created.Value;
            item.FirstObservedPhase = phase;
            item.LastObservedPhase = phase;
            lock (_gate) _tracked.Add(pid, item);
            return item;
        }

        static ulong CurrentCreationFiletime(uint pid)
        {
            IntPtr handle = OpenProcess(0x1000, false, pid); // PROCESS_QUERY_LIMITED_INFORMATION
            if (handle == IntPtr.Zero) throw LastError("OpenProcess active Job Object PID identity " + pid);
            try
            {
                FILETIME created, exited, kernel, user;
                if (!GetProcessTimes(handle, out created, out exited, out kernel, out user))
                    throw LastError("GetProcessTimes active Job Object PID identity " + pid);
                return created.Value;
            }
            finally { CloseHandle(handle); }
        }

        static void UpdateMetrics(TrackedProcess item)
        {
            PROCESS_MEMORY_COUNTERS_EX memory = new PROCESS_MEMORY_COUNTERS_EX();
            memory.cb = (uint)Marshal.SizeOf(typeof(PROCESS_MEMORY_COUNTERS_EX));
            if (!GetProcessMemoryInfo(item.Handle, out memory, memory.cb))
                throw LastError("GetProcessMemoryInfo for PID " + item.Pid);
            PROCESS_IO_COUNTERS io;
            if (!GetProcessIoCounters(item.Handle, out io))
                throw LastError("GetProcessIoCounters for PID " + item.Pid);
            item.CurrentWorkingSet = memory.WorkingSetSize.ToUInt64();
            item.PeakWorkingSet = memory.PeakWorkingSetSize.ToUInt64();
            item.ReadOperations = io.ReadOperationCount;
            item.WriteOperations = io.WriteOperationCount;
            item.OtherOperations = io.OtherOperationCount;
            item.ReadTransferBytes = io.ReadTransferCount;
            item.WriteTransferBytes = io.WriteTransferCount;
            item.OtherTransferBytes = io.OtherTransferCount;
            FILETIME created, exited, kernel, user;
            if (!GetProcessTimes(item.Handle, out created, out exited, out kernel, out user))
                throw LastError("GetProcessTimes terminal state for PID " + item.Pid);
            item.ExitFiletime = exited.Value;
            uint code;
            bool processEnded = !IsActive(item.Handle);
            if (GetExitCodeProcess(item.Handle, out code) && (processEnded || code != STILL_ACTIVE))
                item.ExitCode = code;
            item.MetricsComplete = item.CreationFiletime > 0 && item.PeakWorkingSet > 0 &&
                (!processEnded || item.ExitCode.HasValue);
        }

        static ProcessSample ToSample(TrackedProcess item)
        {
            return new ProcessSample {
                pid = item.Pid,
                parent_pid = item.ParentPid,
                creation_filetime = item.CreationFiletime,
                creation_utc = UtcFromFiletime(item.CreationFiletime).ToString("o"),
                exit_filetime = item.ExitFiletime,
                exit_utc = item.ExitFiletime == 0 ? null : UtcFromFiletime(item.ExitFiletime).ToString("o"),
                current_working_set_bytes = item.CurrentWorkingSet,
                os_lifetime_peak_working_set_bytes = item.PeakWorkingSet,
                read_operations = item.ReadOperations,
                write_operations = item.WriteOperations,
                other_operations = item.OtherOperations,
                read_transfer_bytes = item.ReadTransferBytes,
                write_transfer_bytes = item.WriteTransferBytes,
                other_transfer_bytes = item.OtherTransferBytes,
                exit_code = item.ExitCode,
                first_observed_phase = item.FirstObservedPhase,
                last_observed_phase = item.LastObservedPhase,
                metrics_complete = item.MetricsComplete
            };
        }

        public SnapshotResult Snapshot(string phase)
        {
            if (_disposed) throw new ObjectDisposedException("Supervisor");
            uint[] listed = new uint[0];
            JOBOBJECT_BASIC_ACCOUNTING_INFORMATION accounting = new JOBOBJECT_BASIC_ACCOUNTING_INFORMATION();
            uint activeCount = 0;
            bool reconciled = false;
            for (int attempt = 0; attempt < 8; attempt++)
            {
                lock (_gate)
                {
                    if (_notificationFailure != null)
                        throw new InvalidOperationException("Job Object notification tracking failed closed: " +
                            _notificationFailure.Message, _notificationFailure);
                    _lastObservedPhase = phase;
                    listed = JobPids(_job);
                    Dictionary<uint, uint> parents = ParentMap();
                    foreach (uint pid in listed)
                    {
                        TrackedProcess item;
                        if (!_tracked.TryGetValue(pid, out item))
                        {
                            uint parent;
                            if (!parents.TryGetValue(pid, out parent))
                                throw new InvalidOperationException("Cannot establish parent PID for new Job Object member " + pid);
                            item = OpenAndTrack(pid, parent, phase);
                        }
                        if (IsActive(item.Handle))
                            AssertProcessCreationIdentity(item.CreationFiletime, CurrentCreationFiletime(pid));
                    }

                    foreach (TrackedProcess item in _tracked.Values)
                    {
                        item.LastObservedPhase = phase;
                        UpdateMetrics(item);
                    }

                    accounting = Accounting(_job);
                    activeCount = 0;
                    foreach (TrackedProcess item in _tracked.Values)
                        if (IsActive(item.Handle)) activeCount++;
                    if (accounting.TotalProcesses == checked((uint)_tracked.Count) &&
                        accounting.ActiveProcesses == activeCount)
                    {
                        reconciled = true;
                        break;
                    }
                }
                if (attempt < 7) _notificationObserved.WaitOne(25);
            }
            if (!reconciled)
                throw new InvalidOperationException("Job Object process accounting did not reconcile after bounded retries: total=" +
                    accounting.TotalProcesses + " tracked=" + _tracked.Count + " active=" + accounting.ActiveProcesses +
                    " retained-active=" + activeCount + " listed=" + String.Join(",", Array.ConvertAll(listed, p => p.ToString())));

            List<ProcessSample> rows = new List<ProcessSample>();
            ulong current = 0, peak = 0;
            lock (_gate)
            {
                foreach (TrackedProcess item in _tracked.Values)
                {
                    rows.Add(ToSample(item));
                    if (IsActive(item.Handle))
                        current = checked(current + item.CurrentWorkingSet);
                    peak = checked(peak + item.PeakWorkingSet);
                    if (!item.MetricsComplete)
                        throw new InvalidOperationException("OS lifetime peak is incomplete for PID " + item.Pid);
                }
                return new SnapshotResult {
                    processes = rows.ToArray(),
                    job_total_processes = accounting.TotalProcesses,
                    job_active_processes = accounting.ActiveProcesses,
                    job_terminated_processes = accounting.TotalTerminatedProcesses,
                    sampled_tree_current_working_set_bytes = current,
                    conservative_lifetime_peak_sum_bytes = peak,
                    job_new_process_notifications = _newProcessNotifications,
                    job_exit_process_notifications = _exitProcessNotifications,
                    complete = true
                };
            }
        }

        public void Terminate(uint exitCode)
        {
            if (!TerminateJobObject(_job, exitCode)) throw LastError("TerminateJobObject");
        }

        public static ProcessSample OwnerSample(uint pid)
        {
            IntPtr handle = OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ | SYNCHRONIZE, false, pid);
            if (handle == IntPtr.Zero) throw LastError("OpenProcess owner wrapper");
            try
            {
                TrackedProcess item = new TrackedProcess();
                item.Handle = handle; item.Pid = pid;
                FILETIME created, exited, kernel, user;
                if (!GetProcessTimes(handle, out created, out exited, out kernel, out user))
                    throw LastError("GetProcessTimes owner wrapper");
                item.CreationFiletime = created.Value;
                if (exited.Value != 0) item.ExitFiletime = exited.Value;
                UpdateMetrics(item);
                return ToSample(item);
            }
            finally { CloseHandle(handle); }
        }

        public void Dispose()
        {
            if (_disposed) return;
            _disposed = true;
            _stopping = true;
            _notificationThread.Join();
            // Closing a kill-on-close Job Object prevents children escaping an abruptly
            // terminated wrapper. Normal completion has no active members here.
            CloseHandle(_job);
            lock (_gate)
            {
                foreach (TrackedProcess item in _tracked.Values) CloseHandle(item.Handle);
            }
            CloseHandle(_completionPort);
            _notificationObserved.Dispose();
        }
    }

    public static Supervisor Start(string executable, string argumentLine, string cwd,
        string stdoutPath, string stderrPath, uint ownerPid)
    {
        IntPtr job = CreateJobObjectW(IntPtr.Zero, null);
        if (job == IntPtr.Zero) throw LastError("CreateJobObjectW");
        IntPtr limits = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION)));
        try
        {
            JOBOBJECT_EXTENDED_LIMIT_INFORMATION info = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            Marshal.StructureToPtr(info, limits, false);
            if (!SetInformationJobObject(job, JobObjectExtendedLimitInformation, limits,
                (uint)Marshal.SizeOf(typeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION))))
                throw LastError("SetInformationJobObject kill-on-close");
        }
        catch { CloseHandle(job); throw; }
        finally { Marshal.FreeHGlobal(limits); }

        IntPtr completionPort = CreateIoCompletionPort(new IntPtr(-1), IntPtr.Zero, UIntPtr.Zero, 1);
        if (completionPort == IntPtr.Zero)
        {
            int error = Marshal.GetLastWin32Error();
            CloseHandle(job);
            throw new Win32Exception(error, "CreateIoCompletionPort for Job Object");
        }
        IntPtr association = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(JOBOBJECT_ASSOCIATE_COMPLETION_PORT)));
        try
        {
            JOBOBJECT_ASSOCIATE_COMPLETION_PORT info = new JOBOBJECT_ASSOCIATE_COMPLETION_PORT();
            info.CompletionKey = new IntPtr(unchecked((long)JOB_COMPLETION_KEY.ToUInt64()));
            info.CompletionPort = completionPort;
            Marshal.StructureToPtr(info, association, false);
            if (!SetInformationJobObject(job, JobObjectAssociateCompletionPortInformation, association,
                (uint)Marshal.SizeOf(typeof(JOBOBJECT_ASSOCIATE_COMPLETION_PORT))))
                throw LastError("SetInformationJobObject completion port association");
        }
        catch
        {
            CloseHandle(completionPort);
            CloseHandle(job);
            throw;
        }
        finally { Marshal.FreeHGlobal(association); }

        SECURITY_ATTRIBUTES sa = new SECURITY_ATTRIBUTES();
        sa.nLength = Marshal.SizeOf(typeof(SECURITY_ATTRIBUTES));
        sa.bInheritHandle = true;
        IntPtr stdout = CreateFileW(stdoutPath, 0x40000000, 0x00000001, ref sa, 4, 0x80, IntPtr.Zero);
        if (stdout == new IntPtr(-1)) { int error = Marshal.GetLastWin32Error(); CloseHandle(completionPort); CloseHandle(job); throw new Win32Exception(error, "CreateFile stdout: " + stdoutPath); }
        IntPtr stderr = CreateFileW(stderrPath, 0x40000000, 0x00000001, ref sa, 4, 0x80, IntPtr.Zero);
        if (stderr == new IntPtr(-1)) { int error = Marshal.GetLastWin32Error(); CloseHandle(stdout); CloseHandle(completionPort); CloseHandle(job); throw new Win32Exception(error, "CreateFile stderr: " + stderrPath); }
        IntPtr parentStdin = GetStdHandle(-10);
        IntPtr stdin;
        if (parentStdin == IntPtr.Zero || parentStdin == new IntPtr(-1) ||
            !DuplicateHandle(GetCurrentProcess(), parentStdin, GetCurrentProcess(), out stdin, 0, true, 2))
        {
            int error = Marshal.GetLastWin32Error();
            CloseHandle(stdout); CloseHandle(stderr); CloseHandle(completionPort); CloseHandle(job);
            throw new Win32Exception(error, "DuplicateHandle child standard input");
        }
        if (stdout == new IntPtr(-1) || stderr == new IntPtr(-1) || stdin == new IntPtr(-1))
        {
            int error = Marshal.GetLastWin32Error();
            if (stdout != new IntPtr(-1)) CloseHandle(stdout);
            if (stderr != new IntPtr(-1)) CloseHandle(stderr);
            if (stdin != new IntPtr(-1)) CloseHandle(stdin);
            CloseHandle(completionPort); CloseHandle(job);
            throw new Win32Exception(error, "CreateFile for child standard streams failed with Win32 " + error);
        }
        PROCESS_INFORMATION pi = new PROCESS_INFORMATION();
        Supervisor supervisor = null;
        try
        {
            STARTUPINFO si = new STARTUPINFO();
            si.cb = (uint)Marshal.SizeOf(typeof(STARTUPINFO));
            si.dwFlags = STARTF_USESTDHANDLES;
            si.hStdInput = stdin; si.hStdOutput = stdout; si.hStdError = stderr;
            string commandLine = "\"" + executable + "\" " + argumentLine;
            StringBuilder mutableCommand = new StringBuilder(commandLine);
            if (!CreateProcessW(executable, mutableCommand, IntPtr.Zero, IntPtr.Zero, true,
                CREATE_SUSPENDED | CREATE_NO_WINDOW, IntPtr.Zero, cwd, ref si, out pi))
                throw LastError("CreateProcessW suspended child");
            if (!AssignProcessToJobObject(job, pi.hProcess))
            {
                TerminateJobObject(job, 1);
                throw LastError("AssignProcessToJobObject before child resume");
            }
            supervisor = new Supervisor(job, completionPort, pi.dwProcessId, ownerPid);
            job = IntPtr.Zero;
            completionPort = IntPtr.Zero;
            uint previousSuspendCount = ResumeThread(pi.hThread);
            if (previousSuspendCount == 0xFFFFFFFF) throw LastError("ResumeThread");
            CloseHandle(pi.hProcess);
            pi.hProcess = IntPtr.Zero;
            CloseHandle(pi.hThread);
            CloseHandle(stdout); CloseHandle(stderr); CloseHandle(stdin);
            return supervisor;
        }
        catch
        {
            if (pi.hProcess != IntPtr.Zero) CloseHandle(pi.hProcess);
            if (pi.hThread != IntPtr.Zero) CloseHandle(pi.hThread);
            CloseHandle(stdout); CloseHandle(stderr); CloseHandle(stdin);
            if (supervisor != null) supervisor.Dispose();
            else
            {
                if (completionPort != IntPtr.Zero) CloseHandle(completionPort);
                if (job != IntPtr.Zero) CloseHandle(job);
            }
            throw;
        }
    }

}
