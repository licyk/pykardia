//! Wasmtime host for Python guest callbacks with the same store limits as kardia.
use pyo3::exceptions::{PyException, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyTuple};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::Duration;
use wasmtime::{
    Caller, Config, Engine, Extern, Instance, Linker, Module, ResourceLimiter, Store, StoreLimits,
    StoreLimitsBuilder, Trap,
};

pyo3::create_exception!(_wasm, InstanceFailure, PyException);

struct Limits {
    store: StoreLimits,
    refused: bool,
}

impl ResourceLimiter for Limits {
    fn memory_growing(
        &mut self,
        current: usize,
        desired: usize,
        maximum: Option<usize>,
    ) -> wasmtime::Result<bool> {
        let result = self.store.memory_growing(current, desired, maximum);
        self.refused |= result.is_err();
        result
    }
    fn memory_grow_failed(&mut self, error: wasmtime::Error) -> wasmtime::Result<()> {
        let result = self.store.memory_grow_failed(error);
        self.refused |= result.is_err();
        result
    }
    fn table_growing(
        &mut self,
        current: usize,
        desired: usize,
        maximum: Option<usize>,
    ) -> wasmtime::Result<bool> {
        self.store.table_growing(current, desired, maximum)
    }
    fn table_grow_failed(&mut self, error: wasmtime::Error) -> wasmtime::Result<()> {
        self.store.table_grow_failed(error)
    }
}

struct Data {
    host: Py<PyAny>,
    limits: Limits,
    epoch_failure: Arc<OnceLock<String>>,
}

fn ordinary(e: wasmtime::Error) -> PyErr {
    PyValueError::new_err(format!("{e:#}"))
}

fn classify(error: wasmtime::Error, refused: bool, called: bool) -> PyErr {
    let kind = match error.downcast_ref::<Trap>() {
        _ if refused => "OutOfMemory",
        Some(Trap::OutOfFuel) => "OutOfFuel",
        Some(Trap::Interrupt) => "Timeout",
        Some(_) => "Trap",
        None if called => "Trap",
        None => return ordinary(error),
    };
    InstanceFailure::new_err((kind, format!("{error:#}")))
}

static MACH: Mutex<(bool, bool)> = Mutex::new((true, false));

#[pyfunction]
fn set_macos_mach_ports(enabled: bool) -> PyResult<()> {
    let mut setting = MACH.lock().unwrap();
    if setting.1 && setting.0 != enabled {
        return Err(PyValueError::new_err(
            "macos_use_mach_ports cannot change once a WASM engine exists",
        ));
    }
    setting.0 = enabled;
    Ok(())
}

#[pyclass(frozen)]
struct Compiler {
    epoch_failure: Arc<OnceLock<String>>,
    engine: Engine,
    fuel: Option<u64>,
    memory: Option<usize>,
}

#[pymethods]
impl Compiler {
    #[new]
    fn new(fuel: Option<u64>, memory: Option<usize>, timed: bool) -> PyResult<Self> {
        let mut config = Config::new();
        let mut setting = MACH.lock().unwrap();
        config
            .consume_fuel(fuel.is_some())
            .epoch_interruption(timed)
            .macos_use_mach_ports(setting.0);
        let engine = Engine::new(&config).map_err(ordinary)?;
        setting.1 = true;
        let epoch_failure = Arc::new(OnceLock::new());
        if timed {
            let failure = epoch_failure.clone();
            let weak = engine.weak();
            std::thread::Builder::new()
                .name("wasm-epoch".into())
                .spawn(move || {
                    let tick = || {
                        while let Some(engine) = weak.upgrade() {
                            engine.increment_epoch();
                            drop(engine);
                            std::thread::sleep(Duration::from_millis(10));
                        }
                    };
                    if let Err(payload) = catch_unwind(AssertUnwindSafe(tick)) {
                        let message = payload
                            .downcast_ref::<String>()
                            .map(String::as_str)
                            .or_else(|| payload.downcast_ref::<&str>().copied())
                            .unwrap_or("wasm-epoch panicked");
                        let _ = failure.set(message.to_owned());
                    }
                })?;
        }
        Ok(Self {
            epoch_failure,
            engine,
            fuel,
            memory,
        })
    }

    fn compile(&self, py: Python<'_>, bytes: &[u8]) -> PyResult<Compiled> {
        let module = py
            .detach(|| Module::new(&self.engine, bytes))
            .map_err(ordinary)?;
        Ok(Compiled {
            epoch_failure: self.epoch_failure.clone(),
            module,
            memory: self.memory,
            fuel: self.fuel,
        })
    }
}

#[pyclass(frozen)]
struct Compiled {
    epoch_failure: Arc<OnceLock<String>>,
    module: Module,
    memory: Option<usize>,
    fuel: Option<u64>,
}

#[pymethods]
impl Compiled {
    fn instantiate(
        &self,
        py: Python<'_>,
        host: Py<PyAny>,
        ticks: Option<u64>,
    ) -> PyResult<Running> {
        py.detach(move || {
            let engine = self.module.engine();
            let mut builder = StoreLimitsBuilder::new().trap_on_grow_failure(true);
            if let Some(bytes) = self.memory {
                builder = builder.memory_size(bytes);
            }
            let mut store = Store::new(
                engine,
                Data {
                    epoch_failure: self.epoch_failure.clone(),
                    host,
                    limits: Limits {
                        store: builder.build(),
                        refused: false,
                    },
                },
            );
            store.limiter(|data| &mut data.limits);
            budget(&mut store, self.fuel, ticks)?;
            let mut linker = Linker::new(engine);
            for module in ["cordis", "kardia"] {
                imports(&mut linker, module).map_err(ordinary)?;
            }
            let instance = linker
                .instantiate(&mut store, &self.module)
                .map_err(|e| classify(e, store.data().limits.refused, false))?;
            Ok(Running {
                store,
                instance,
                fuel: self.fuel,
            })
        })
    }
}

fn budget(store: &mut Store<Data>, fuel: Option<u64>, ticks: Option<u64>) -> PyResult<()> {
    if let Some(fuel) = fuel {
        store.set_fuel(fuel).map_err(ordinary)?;
    }
    if let Some(ticks) = ticks {
        if let Some(reason) = store.data().epoch_failure.get() {
            return Err(InstanceFailure::new_err(("Panicked", reason.clone())));
        }
        store.set_epoch_deadline(ticks);
    }
    store.data_mut().limits.refused = false;
    Ok(())
}

#[pyclass]
struct Running {
    store: Store<Data>,
    instance: Instance,
    fuel: Option<u64>,
}

#[pymethods]
impl Running {
    fn call(
        &mut self,
        py: Python<'_>,
        export: &str,
        length: i32,
        ticks: Option<u64>,
    ) -> PyResult<i32> {
        py.detach(|| {
            let store = &mut self.store;
            budget(store, self.fuel, ticks)?;
            let Some((name, func)) = ["kardia", "cordis"].iter().find_map(|prefix| {
                let name = format!("{prefix}_{export}");
                self.instance
                    .get_func(&mut *store, &name)
                    .map(|func| (name, func))
            }) else {
                return if export == "dispose" {
                    Ok(0)
                } else {
                    Err(PyValueError::new_err(format!(
                        "failed to find function export `cordis_{export}`"
                    )))
                };
            };
            let signature = |e: wasmtime::Error| {
                ordinary(e.context(format!("failed to convert function `{name}` to given type")))
            };
            let result = match export {
                "meta" => func
                    .typed::<(), i32>(&*store)
                    .map_err(signature)?
                    .call(&mut *store, ()),
                "dispose" => func
                    .typed::<(), ()>(&*store)
                    .map_err(ordinary)?
                    .call(&mut *store, ())
                    .map(|_| 0),
                _ => func
                    .typed::<i32, i32>(&*store)
                    .map_err(signature)?
                    .call(&mut *store, length),
            };
            result.map_err(|e| classify(e, store.data().limits.refused, true))
        })
    }
}

fn memory(caller: &mut Caller<'_, Data>) -> wasmtime::Result<wasmtime::Memory> {
    caller
        .get_export("memory")
        .and_then(Extern::into_memory)
        .ok_or_else(|| wasmtime::Error::msg("the guest exports no memory"))
}

fn bounds() -> wasmtime::Error {
    wasmtime::Error::msg("guest memory access out of bounds")
}

fn callback(
    caller: &mut Caller<'_, Data>,
    method: &str,
    level: Option<i32>,
    spans: &[(i32, i32)],
) -> wasmtime::Result<i32> {
    let mem = memory(caller)?;
    let bytes = mem.data(&*caller);
    Python::attach(|py| {
        let mut args: Vec<Bound<'_, PyAny>> =
            Vec::with_capacity(spans.len() + usize::from(level.is_some()));
        if let Some(level) = level {
            args.push(level.into_pyobject(py)?.into_any());
        }
        for &(ptr, len) in spans {
            let start = ptr as u32 as usize;
            let slice = bytes
                .get(start..start.checked_add(len as u32 as usize).ok_or_else(bounds)?)
                .ok_or_else(bounds)?;
            args.push(PyBytes::new(py, slice).into_any());
        }
        let result = caller
            .data()
            .host
            .call_method1(py, method, PyTuple::new(py, args)?)?;
        Ok(if result.is_none(py) {
            0
        } else {
            result.extract(py)?
        })
    })
}

fn imports(linker: &mut Linker<Data>, module: &str) -> wasmtime::Result<()> {
    linker.func_wrap(
        module,
        "read",
        |mut c: Caller<'_, Data>, ptr: i32| -> wasmtime::Result<()> {
            let mem = memory(&mut c)?;
            Python::attach(|py| {
                let msg = c.data().host.getattr(py, "message")?;
                let bytes = msg
                    .bind(py)
                    .cast::<PyBytes>()
                    .map_err(PyErr::from)?
                    .as_bytes();
                mem.write(&mut c, ptr as u32 as usize, bytes)
                    .map_err(|_| bounds())
            })
        },
    )?;
    linker.func_wrap(
        module,
        "write",
        |mut c: Caller<'_, Data>, p: i32, l: i32| {
            callback(&mut c, "write", None, &[(p, l)]).map(|_| ())
        },
    )?;
    linker.func_wrap(
        module,
        "log",
        |mut c: Caller<'_, Data>, level: i32, p: i32, l: i32| {
            callback(&mut c, "log_raw", Some(level), &[(p, l)]).map(|_| ())
        },
    )?;
    linker.func_wrap(
        module,
        "provide",
        |mut c: Caller<'_, Data>, k: i32, l: i32, v: i32, n: i32| {
            callback(&mut c, "provide_raw", None, &[(k, l), (v, n)])
        },
    )?;
    linker.func_wrap(module, "view", |mut c: Caller<'_, Data>, k: i32, l: i32| {
        callback(&mut c, "view_raw", None, &[(k, l)])
    })?;
    linker.func_wrap(
        module,
        "invoke",
        |mut c: Caller<'_, Data>, k: i32, l: i32, m: i32, n: i32, a: i32, b: i32| {
            callback(&mut c, "invoke_raw", None, &[(k, l), (m, n), (a, b)])
        },
    )?;
    Ok(())
}

#[pymodule]
fn _wasm(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<Compiler>()?;
    module.add_class::<Compiled>()?;
    module.add_class::<Running>()?;
    module.add("InstanceFailure", module.py().get_type::<InstanceFailure>())?;
    module.add_function(wrap_pyfunction!(set_macos_mach_ports, module)?)?;
    Ok(())
}
