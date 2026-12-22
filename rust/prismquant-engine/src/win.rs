//! Windows 平台原语：命名 Mutex 单实例锁、Job Object 子进程树守护、RSS 查询、本地时区偏移。

#[cfg(windows)]
mod imp {
    use crate::log;
    use std::ffi::OsStr;
    use std::mem::size_of;
    use std::os::windows::ffi::OsStrExt;
    use std::os::windows::io::AsRawHandle;
    use std::process::Child;
    use std::ptr::null;
    use windows_sys::Win32::Foundation::{
        CloseHandle, GetLastError, ERROR_ALREADY_EXISTS, HANDLE, INVALID_HANDLE_VALUE, SYSTEMTIME,
    };
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
        SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };
    use windows_sys::Win32::System::ProcessStatus::{
        K32GetProcessMemoryInfo, PROCESS_MEMORY_COUNTERS,
    };
    use windows_sys::Win32::System::SystemInformation::{GetLocalTime, GetSystemTime};
    use windows_sys::Win32::System::Threading::{CreateMutexW, GetCurrentProcess};

    fn to_wide(s: &str) -> Vec<u16> {
        OsStr::new(s).encode_wide().chain(Some(0)).collect()
    }

    /// 进程级 OS 命名互斥体（同端口仅允许一个活跃引擎实例）。
    pub struct SingleInstance {
        handle: HANDLE,
    }

    unsafe impl Send for SingleInstance {}
    unsafe impl Sync for SingleInstance {}

    impl SingleInstance {
        pub fn acquire(port: u16) -> Result<Self, String> {
            let name = to_wide(&format!("Local\\PrismQuantEngineRS_{port}"));
            let h = unsafe { CreateMutexW(null(), 0, name.as_ptr()) };
            if h.is_null() || h == INVALID_HANDLE_VALUE {
                return Err(format!("CreateMutexW failed (port {port})"));
            }
            if unsafe { GetLastError() } == ERROR_ALREADY_EXISTS {
                unsafe { CloseHandle(h) };
                return Err(format!("another prismquant-engine instance is already listening for port {port}"));
            }
            Ok(Self { handle: h })
        }
    }

    impl Drop for SingleInstance {
        fn drop(&mut self) {
            if !self.handle.is_null() {
                unsafe { CloseHandle(self.handle) };
            }
        }
    }

    /// Windows Job Object：携带 KILL_ON_JOB_CLOSE，本进程无论正常退出还是被强杀，OS 内核自动清理全部子进程树。
    pub struct JobGuard {
        handle: HANDLE,
    }

    unsafe impl Send for JobGuard {}
    unsafe impl Sync for JobGuard {}

    impl JobGuard {
        pub fn create() -> Result<Self, String> {
            let h = unsafe { CreateJobObjectW(null(), null()) };
            if h.is_null() || h == INVALID_HANDLE_VALUE {
                return Err("CreateJobObjectW failed".into());
            }
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = unsafe { std::mem::zeroed() };
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            let ok = unsafe {
                SetInformationJobObject(
                    h,
                    JobObjectExtendedLimitInformation,
                    &info as *const _ as *const _,
                    size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
                )
            };
            if ok == 0 {
                unsafe { CloseHandle(h) };
                return Err("SetInformationJobObject(KILL_ON_JOB_CLOSE) failed".into());
            }
            Ok(Self { handle: h })
        }

        pub fn assign(&self, child: &Child) -> Result<(), String> {
            let proc_handle = child.as_raw_handle() as HANDLE;
            let ok = unsafe { AssignProcessToJobObject(self.handle, proc_handle) };
            if ok == 0 {
                return Err("AssignProcessToJobObject failed".into());
            }
            Ok(())
        }
    }

    impl Drop for JobGuard {
        fn drop(&mut self) {
            if !self.handle.is_null() {
                log!("closing Job Object (OS will terminate supervised process tree)");
                unsafe { CloseHandle(self.handle) };
            }
        }
    }

    /// 启动并托管可选 Python 子命令。
    pub fn spawn_supervised(cmd_line: &str) -> Result<(JobGuard, Child), String> {
        let guard = JobGuard::create()?;
        let child = std::process::Command::new("cmd.exe")
            .args(["/C", cmd_line])
            .stdin(std::process::Stdio::null())
            .spawn()
            .map_err(|e| format!("failed to spawn supervised command: {e}"))?;
        guard.assign(&child)?;
        log!("supervising child PID={} under Job Object KILL_ON_JOB_CLOSE", child.id());
        Ok((guard, child))
    }

    /// 当前进程 Working Set（MB）。
    pub fn rss_mb() -> f64 {
        unsafe {
            let mut pmc: PROCESS_MEMORY_COUNTERS = std::mem::zeroed();
            pmc.cb = size_of::<PROCESS_MEMORY_COUNTERS>() as u32;
            if K32GetProcessMemoryInfo(GetCurrentProcess(), &mut pmc, pmc.cb) != 0 {
                ((pmc.WorkingSetSize as f64 / (1024.0 * 1024.0)) * 100.0).round() / 100.0
            } else {
                0.0
            }
        }
    }

    /// 本地时间相对 UTC 的分钟偏移（不引入 chrono/time）。
    pub fn local_tz_offset_min() -> i32 {
        use crate::util::days_from_civil;
        unsafe {
            let mut sys: SYSTEMTIME = std::mem::zeroed();
            let mut loc: SYSTEMTIME = std::mem::zeroed();
            GetSystemTime(&mut sys);
            GetLocalTime(&mut loc);
            let s_min = days_from_civil(sys.wYear as i64, sys.wMonth as i64, sys.wDay as i64) * 1440
                + sys.wHour as i64 * 60
                + sys.wMinute as i64;
            let l_min = days_from_civil(loc.wYear as i64, loc.wMonth as i64, loc.wDay as i64) * 1440
                + loc.wHour as i64 * 60
                + loc.wMinute as i64;
            (l_min - s_min) as i32
        }
    }
}

#[cfg(not(windows))]
mod imp {
    use std::process::Child;

    pub struct SingleInstance;
    impl SingleInstance {
        pub fn acquire(_port: u16) -> Result<Self, String> {
            Ok(Self)
        }
    }

    pub struct JobGuard;
    pub fn spawn_supervised(cmd_line: &str) -> Result<(JobGuard, Child), String> {
        let child = std::process::Command::new("sh")
            .args(["-c", cmd_line])
            .spawn()
            .map_err(|e| e.to_string())?;
        Ok((JobGuard, child))
    }

    pub fn rss_mb() -> f64 {
        0.0
    }

    pub fn local_tz_offset_min() -> i32 {
        0
    }
}

pub use imp::*;
