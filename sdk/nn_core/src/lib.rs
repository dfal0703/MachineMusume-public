//! 머신무스메 신경망 실행 코어 (WASM, 모델 ABI v1).
//!
//! 플랫폼이 미리 빌드해 두는 범용 코어다. 사용자는 가중치(`data.bin`)만 만들면 되고, 이 코어가 그것을 읽어 MLP 를 실행한다.
//! 규칙과 형식은 docs/MODEL_INTERFACE.md 와 sdk/README.md 에 있다.
//!
//! - 가져오기(import)가 하나도 없다. 시스템 호출을 하지 않는다.
//! - 모든 메모리는 정적이다(할당기 없음). 입력 크기는 상수로 제한한다.
//! - `exp`/`tanh` 를 직접 구현해서 라이브러리나 플랫폼에 따라 결과가 달라지지 않는다.
//!
//! data.bin 형식 (모두 little-endian, 4바이트 정렬)
//!   헤더 32바이트: magic "MMN1", version(=1), total_len, obs_dim, act_dim, n_layers, flags, reserved(=0)
//!   flags bit0 = 관측 정규화 있음 -> f32 mean[obs_dim], f32 inv_std[obs_dim] 가 헤더 바로 뒤에 온다
//!   이어서 레이어 n_layers 개: u32 type(=0 dense), u32 in, u32 out, u32 activation, f32 W[out][in] (행 우선), f32 b[out]
//!   activation: 0 identity, 1 tanh, 2 relu, 3 sigmoid
#![no_std]

use core::ptr::{addr_of, addr_of_mut};

#[panic_handler]
fn panic(_info: &core::panic::PanicInfo) -> ! {
    core::arch::wasm32::unreachable()
}

const ABI_VERSION: i32 = 1;
const MAGIC: u32 = 0x314E_4D4D; // 바이트 'M','M','N','1'
const HEADER: usize = 32;
const MAX_DATA: usize = 8 * 1024 * 1024;
const MAX_DIM: usize = 1024;
const MAX_LAYERS: usize = 16;

#[repr(C, align(16))]
struct Data([u8; MAX_DATA]);

#[derive(Clone, Copy)]
struct Layer {
    inp: usize,
    out: usize,
    act: u32,
    w: usize, // DATA 안의 바이트 위치
    b: usize,
}

static mut DATA: Data = Data([0; MAX_DATA]);
static mut OBS: [f32; MAX_DIM] = [0.0; MAX_DIM];
static mut ACT: [f32; MAX_DIM] = [0.0; MAX_DIM];
static mut BUF: [[f32; MAX_DIM]; 2] = [[0.0; MAX_DIM]; 2];
static mut LAYERS: [Layer; MAX_LAYERS] = [Layer { inp: 0, out: 0, act: 0, w: 0, b: 0 }; MAX_LAYERS];
static mut N_LAYERS: usize = 0;
static mut OBS_DIM: usize = 0;
static mut ACT_DIM: usize = 0;
static mut HAS_NORM: bool = false;
static mut NORM_MEAN: usize = 0;
static mut NORM_ISTD: usize = 0;
static mut INITED: bool = false;

// ---------- 수학 (표준 라이브러리 없이) ----------

fn exp_f32(x: f32) -> f32 {
    let x = if x > 88.0 {
        88.0
    } else if x < -87.0 {
        -87.0
    } else {
        x
    };
    let t = x * 1.442_695_f32;
    let k = if t >= 0.0 { (t + 0.5) as i32 } else { (t - 0.5) as i32 };
    let kf = k as f32;
    let r = x - kf * 0.693_145_75_f32 - kf * 1.428_606_8e-6_f32; // |r| <= 0.35
    let p = 1.0
        + r * (1.0
            + r * (0.5
                + r * (1.0 / 6.0 + r * (1.0 / 24.0 + r * (1.0 / 120.0 + r * (1.0 / 720.0))))));
    let scale = f32::from_bits(((k + 127) as u32) << 23); // 2^k, k 는 -126..=127
    p * scale
}

fn tanh_f32(x: f32) -> f32 {
    let ax = if x < 0.0 { -x } else { x };
    if ax < 0.35 {
        let x2 = x * x;
        return x
            * (1.0
                + x2 * (-1.0 / 3.0
                    + x2 * (2.0 / 15.0 + x2 * (-17.0 / 315.0 + x2 * (62.0 / 2835.0)))));
    }
    if ax > 9.0 {
        return if x < 0.0 { -1.0 } else { 1.0 };
    }
    let e = exp_f32(2.0 * ax);
    let t = (e - 1.0) / (e + 1.0);
    if x < 0.0 {
        -t
    } else {
        t
    }
}

fn activate(kind: u32, v: f32) -> f32 {
    match kind {
        1 => tanh_f32(v),
        2 => {
            if v > 0.0 {
                v
            } else {
                0.0
            }
        }
        3 => 1.0 / (1.0 + exp_f32(-v)),
        _ => v,
    }
}

// ---------- data.bin 읽기 ----------

unsafe fn data_base() -> *const u8 {
    addr_of!(DATA) as *const u8
}

unsafe fn rd_u32(off: usize) -> u32 {
    core::ptr::read_unaligned(data_base().add(off) as *const u32)
}

unsafe fn f32_at(off: usize) -> *const f32 {
    data_base().add(off) as *const f32
}

/// data.bin 을 해석한다. 0 이면 성공, 아니면 오류 코드:
/// 1 magic 불일치(데이터 없음 포함), 2 version, 3 길이, 4 차원/개수, 5 레이어 연결, 6 지원하지 않는 종류, 7 잘림, 8 남는 바이트
unsafe fn parse() -> i32 {
    if rd_u32(0) != MAGIC {
        return 1;
    }
    if rd_u32(4) != 1 {
        return 2;
    }
    let total = rd_u32(8) as usize;
    if total < HEADER || total > MAX_DATA || total % 4 != 0 {
        return 3;
    }
    let obs_dim = rd_u32(12) as usize;
    let act_dim = rd_u32(16) as usize;
    let n_layers = rd_u32(20) as usize;
    let flags = rd_u32(24);
    if obs_dim == 0 || obs_dim > MAX_DIM || act_dim == 0 || act_dim > MAX_DIM {
        return 4;
    }
    if n_layers == 0 || n_layers > MAX_LAYERS || flags & !1 != 0 || rd_u32(28) != 0 {
        return 4;
    }
    let mut cur = HEADER;
    if flags & 1 != 0 {
        let need = obs_dim * 8;
        if cur + need > total {
            return 7;
        }
        NORM_MEAN = cur;
        NORM_ISTD = cur + obs_dim * 4;
        HAS_NORM = true;
        cur += need;
    }
    let layers = addr_of_mut!(LAYERS) as *mut Layer;
    let mut prev = obs_dim;
    for l in 0..n_layers {
        if cur + 16 > total {
            return 7;
        }
        let ty = rd_u32(cur);
        let inp = rd_u32(cur + 4) as usize;
        let out = rd_u32(cur + 8) as usize;
        let act = rd_u32(cur + 12);
        cur += 16;
        if ty != 0 || act > 3 {
            return 6;
        }
        if inp != prev {
            return 5;
        }
        if out == 0 || out > MAX_DIM {
            return 4;
        }
        let wbytes = inp * out * 4; // inp, out <= 1024 이므로 넘치지 않는다
        let bbytes = out * 4;
        if cur + wbytes + bbytes > total {
            return 7;
        }
        *layers.add(l) = Layer { inp, out, act, w: cur, b: cur + wbytes };
        cur += wbytes + bbytes;
        prev = out;
    }
    if prev != act_dim {
        return 5;
    }
    if cur != total {
        return 8;
    }
    OBS_DIM = obs_dim;
    ACT_DIM = act_dim;
    N_LAYERS = n_layers;
    INITED = true;
    0
}

// ---------- 모델 ABI v1 ----------

#[no_mangle]
pub extern "C" fn abi_version() -> i32 {
    ABI_VERSION
}

#[no_mangle]
pub extern "C" fn obs_dim() -> i32 {
    unsafe { OBS_DIM as i32 }
}

#[no_mangle]
pub extern "C" fn act_dim() -> i32 {
    unsafe { ACT_DIM as i32 }
}

#[no_mangle]
pub extern "C" fn obs_ptr() -> i32 {
    addr_of_mut!(OBS) as usize as i32
}

#[no_mangle]
pub extern "C" fn act_ptr() -> i32 {
    addr_of_mut!(ACT) as usize as i32
}

#[no_mangle]
pub extern "C" fn data_ptr() -> i32 {
    addr_of_mut!(DATA) as usize as i32
}

#[no_mangle]
pub extern "C" fn data_len() -> i32 {
    MAX_DATA as i32
}

/// 호스트가 data.bin 을 data_ptr 에 복사한 뒤 한 번 부른다. 0 이면 성공.
#[no_mangle]
pub extern "C" fn init(_seed: i32) -> i32 {
    unsafe {
        INITED = false;
        HAS_NORM = false;
        N_LAYERS = 0;
        OBS_DIM = 0;
        ACT_DIM = 0;
        parse()
    }
}

/// 제어 스텝마다 한 번: obs_ptr 의 관측을 읽어 act_ptr 에 행동을 쓴다.
#[no_mangle]
pub extern "C" fn step() {
    unsafe {
        let act = addr_of_mut!(ACT) as *mut f32;
        if !INITED {
            for j in 0..MAX_DIM {
                *act.add(j) = 0.0;
            }
            return;
        }
        let obs = addr_of!(OBS) as *const f32;
        let b0 = addr_of_mut!(BUF) as *mut f32;
        let b1 = b0.add(MAX_DIM);
        let (mut src, mut dst) = (b0, b1);
        if HAS_NORM {
            let mean = f32_at(NORM_MEAN);
            let istd = f32_at(NORM_ISTD);
            for i in 0..OBS_DIM {
                *src.add(i) = (*obs.add(i) - *mean.add(i)) * *istd.add(i);
            }
        } else {
            for i in 0..OBS_DIM {
                *src.add(i) = *obs.add(i);
            }
        }
        let layers = addr_of!(LAYERS) as *const Layer;
        for l in 0..N_LAYERS {
            let ly = *layers.add(l);
            let w = f32_at(ly.w);
            let bias = f32_at(ly.b);
            for j in 0..ly.out {
                let row = w.add(j * ly.inp);
                let mut acc = *bias.add(j);
                for i in 0..ly.inp {
                    acc += *row.add(i) * *src.add(i);
                }
                *dst.add(j) = activate(ly.act, acc);
            }
            core::mem::swap(&mut src, &mut dst);
        }
        for j in 0..ACT_DIM {
            *act.add(j) = *src.add(j);
        }
    }
}
