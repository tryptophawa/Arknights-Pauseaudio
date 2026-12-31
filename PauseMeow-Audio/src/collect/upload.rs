//! The audio edition has no telemetry endpoint. Old UI code cannot submit data.
use crate::collect::model::{上报回执, 采集错误};

pub fn 读取上报地址() -> String {
    String::new()
}

pub(crate) fn 上报(_地址: &str, _邮箱: &str) -> Result<上报回执, 采集错误> {
    Err(采集错误::网络 { 地址: String::new(), 原因: "音频版已关闭信息上报".into() })
}
