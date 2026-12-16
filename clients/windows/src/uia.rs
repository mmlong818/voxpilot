//! UI Automation elements to the core's normalized accessibility nodes, plus
//! the native Windows `WinUiaBackend` implementing `Accessibility`.
//!
//! Pure mapping and privacy rules run on any OS. On Windows, `WinUiaBackend`
//! scopes every read and action strictly to the bound `TargetBinding` (PID +
//! creation time), never reads password field values or children, and acts
//! through UIA patterns (`Invoke`, `Toggle`, `SelectionItem`, `Value`,
//! `SetFocus`) without taking the user's pointer.

use freefall_client_core::backend::{Accessibility, AxAction};
#[cfg(windows)]
use freefall_client_core::privacy::ProcessProbe;
use freefall_client_core::privacy::{AxNode, TargetBinding};
use freefall_client_core::protocol::AxElement;

use crate::proc::WinProcessProbe;

/// UIA_*ControlTypeId values.
pub mod control {
    pub const BUTTON: i32 = 50000;
    pub const CHECK_BOX: i32 = 50002;
    pub const COMBO_BOX: i32 = 50003;
    pub const EDIT: i32 = 50004;
    pub const HYPERLINK: i32 = 50005;
    pub const IMAGE: i32 = 50006;
    pub const LIST_ITEM: i32 = 50007;
    pub const MENU_ITEM: i32 = 50011;
    pub const RADIO_BUTTON: i32 = 50013;
    pub const SLIDER: i32 = 50015;
    pub const SPINNER: i32 = 50016;
    pub const TAB_ITEM: i32 = 50019;
    pub const TEXT: i32 = 50020;
    pub const TREE_ITEM: i32 = 50024;
    pub const DATA_ITEM: i32 = 50029;
    pub const DOCUMENT: i32 = 50030;
    pub const SPLIT_BUTTON: i32 = 50031;
    pub const WINDOW: i32 = 50032;
}

pub fn role(control_type: i32) -> &'static str {
    use control::*;
    match control_type {
        BUTTON | SPLIT_BUTTON => "button",
        EDIT | DOCUMENT => "field",
        HYPERLINK => "link",
        TAB_ITEM => "tab",
        MENU_ITEM => "menuitem",
        DATA_ITEM => "cell",
        LIST_ITEM | TREE_ITEM => "row",
        CHECK_BOX => "checkbox",
        RADIO_BUTTON => "radio",
        COMBO_BOX => "combobox",
        SLIDER | SPINNER => "slider",
        TEXT => "text",
        IMAGE => "image",
        WINDOW => "window",
        _ => "group",
    }
}

/// The UIA properties the backend caches for each element.
#[derive(Debug, Clone, Default)]
pub struct UiaElement {
    pub control_type: i32,
    pub name: String,
    pub automation_id: String,
    pub help_text: String,
    /// ValuePattern.Value; never read for password fields.
    pub value: Option<String>,
    pub is_enabled: bool,
    /// UIA_IsPasswordPropertyId.
    pub is_password: bool,
    pub process_id: u32,
    /// BoundingRectangle mapped to frame pixels by the backend.
    pub rect: [i64; 4],
    pub children: Vec<UiaElement>,
}

fn non_empty(s: &str) -> Option<String> {
    (!s.trim().is_empty()).then(|| s.to_string())
}

/// Map a global UIA bounding rect `[left, top, right, bottom]` into `[x, y, w, h]`
/// pixels of a captured frame representing `region` (`[rx, ry, rw, rh]`).
pub fn map_rect_to_frame(win_rect: [i32; 4], region: [f64; 4], frame: [u32; 2]) -> [i64; 4] {
    if region[2] <= 0.0 || region[3] <= 0.0 || frame[0] == 0 || frame[1] == 0 {
        return [0, 0, 0, 0];
    }
    let sx = frame[0] as f64 / region[2];
    let sy = frame[1] as f64 / region[3];
    let x = ((win_rect[0] as f64 - region[0]) * sx).round() as i64;
    let y = ((win_rect[1] as f64 - region[1]) * sy).round() as i64;
    let w = (((win_rect[2] - win_rect[0]).max(0) as f64) * sx).round() as i64;
    let h = (((win_rect[3] - win_rect[1]).max(0) as f64) * sy).round() as i64;
    [x, y, w, h]
}

/// Check whether a candidate `UiaElement` matches the `AxElement` requested by the brain.
pub fn matches_ax_element(candidate: &UiaElement, wanted: &AxElement) -> bool {
    if role(candidate.control_type) != wanted.role {
        return false;
    }
    if let Some(ref wid) = wanted.id
        && !wid.is_empty()
        && candidate.automation_id == *wid
    {
        return true;
    }
    if let Some(ref wtitle) = wanted.title
        && !wtitle.is_empty()
        && candidate.name == *wtitle
    {
        return true;
    }
    candidate.rect == [wanted.x, wanted.y, wanted.w, wanted.h]
}

/// `start_time` answers the start time of a pid (GetProcessTimes), so each
/// node carries the app instance it belongs to and the core can drop nodes
/// of any other process.
pub fn to_ax(e: &UiaElement, start_time: &dyn Fn(u32) -> Option<u64>) -> AxNode {
    AxNode {
        role: role(e.control_type).to_string(),
        title: non_empty(&e.name),
        label: non_empty(&e.help_text),
        placeholder: None,
        id: non_empty(&e.automation_id),
        value: if e.is_password { None } else { e.value.clone() },
        enabled: e.is_enabled,
        secure: e.is_password,
        owner: start_time(e.process_id).map(|start_time| TargetBinding { pid: e.process_id, start_time }),
        rect: e.rect,
        children: if e.is_password { Vec::new() } else { e.children.iter().map(|c| to_ax(c, start_time)).collect() },
    }
}

/// Native Windows UI Automation backend implementing `Accessibility`.
pub struct WinUiaBackend {
    #[cfg_attr(not(windows), allow(dead_code))]
    probe: WinProcessProbe,
    pub max_depth: usize,
    pub max_nodes: usize,
}

impl Default for WinUiaBackend {
    fn default() -> Self {
        Self::new()
    }
}

impl WinUiaBackend {
    pub fn new() -> Self {
        Self { probe: WinProcessProbe::new(), max_depth: 10, max_nodes: 400 }
    }
}

#[cfg(windows)]
mod win_impl {
    use super::*;
    use std::ffi::c_void;
    use windows::core::{BSTR, Interface};
    use windows::Win32::Foundation::HWND;
    use windows::Win32::System::Com::{
        CoCreateInstance, CoInitializeEx, CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED,
    };
    use windows::Win32::UI::Accessibility::{
        CUIAutomation, IUIAutomation, IUIAutomationElement, IUIAutomationInvokePattern,
        IUIAutomationSelectionItemPattern, IUIAutomationTogglePattern, IUIAutomationTreeWalker,
        IUIAutomationValuePattern, UIA_InvokePatternId, UIA_SelectionItemPatternId,
        UIA_TogglePatternId, UIA_ValuePatternId,
    };

    fn create_uia() -> Result<IUIAutomation, String> {
        unsafe {
            let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
            CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER)
                .map_err(|e| format!("IUIAutomation init failed: {e}"))
        }
    }

    fn read_uia_node(
        elem: &IUIAutomationElement,
        walker: &IUIAutomationTreeWalker,
        target_pid: u32,
        region: [f64; 4],
        frame: [u32; 2],
        depth: usize,
        max_depth: usize,
        budget: &mut usize,
    ) -> Option<UiaElement> {
        if *budget == 0 {
            return None;
        }
        *budget -= 1;

        let pid = unsafe { elem.CurrentProcessId().ok()? } as u32;
        if pid != target_pid {
            return None;
        }
        let control_type = unsafe { elem.CurrentControlType().ok()?.0 };
        let name = unsafe { elem.CurrentName().map(|b| b.to_string()).unwrap_or_default() };
        let automation_id = unsafe { elem.CurrentAutomationId().map(|b| b.to_string()).unwrap_or_default() };
        let help_text = unsafe { elem.CurrentHelpText().map(|b| b.to_string()).unwrap_or_default() };
        let is_enabled = unsafe { elem.CurrentIsEnabled().map(|b| b.as_bool()).unwrap_or(true) };
        let is_password = unsafe { elem.CurrentIsPassword().map(|b| b.as_bool()).unwrap_or(false) };
        let raw_rect = unsafe { elem.CurrentBoundingRectangle().unwrap_or_default() };
        let rect = map_rect_to_frame(
            [raw_rect.left, raw_rect.top, raw_rect.right, raw_rect.bottom],
            region,
            frame,
        );

        let value = if is_password {
            None
        } else {
            unsafe { elem.GetCurrentPattern(UIA_ValuePatternId).ok() }
                .and_then(|p| p.cast::<IUIAutomationValuePattern>().ok())
                .and_then(|vp| unsafe { vp.CurrentValue().ok() })
                .map(|b| b.to_string())
                .filter(|s| !s.is_empty())
        };

        let mut children = Vec::new();
        if !is_password && depth < max_depth && *budget > 0 {
            if let Ok(mut child) = unsafe { walker.GetFirstChildElement(elem) } {
                loop {
                    if *budget == 0 {
                        break;
                    }
                    if let Some(node) = read_uia_node(
                        &child,
                        walker,
                        target_pid,
                        region,
                        frame,
                        depth + 1,
                        max_depth,
                        budget,
                    ) {
                        children.push(node);
                    }
                    match unsafe { walker.GetNextSiblingElement(&child) } {
                        Ok(next) => child = next,
                        Err(_) => break,
                    }
                }
            }
        }

        Some(UiaElement {
            control_type,
            name,
            automation_id,
            help_text,
            value,
            is_enabled,
            is_password,
            process_id: pid,
            rect,
            children,
        })
    }

    fn find_element_in_tree(
        elem: &IUIAutomationElement,
        walker: &IUIAutomationTreeWalker,
        target_pid: u32,
        wanted: &AxElement,
        depth: usize,
        budget: &mut usize,
    ) -> Option<IUIAutomationElement> {
        if *budget == 0 {
            return None;
        }
        *budget -= 1;

        let pid = unsafe { elem.CurrentProcessId().ok()? } as u32;
        if pid != target_pid {
            return None;
        }
        let is_password = unsafe { elem.CurrentIsPassword().map(|b| b.as_bool()).unwrap_or(false) };
        if is_password {
            return None; // Never target or descend into password fields
        }
        let control_type = unsafe { elem.CurrentControlType().ok()?.0 };
        let name = unsafe { elem.CurrentName().map(|b| b.to_string()).unwrap_or_default() };
        let automation_id = unsafe { elem.CurrentAutomationId().map(|b| b.to_string()).unwrap_or_default() };
        let probe_el = UiaElement {
            control_type,
            name,
            automation_id,
            process_id: pid,
            ..Default::default()
        };
        if matches_ax_element(&probe_el, wanted) {
            return Some(elem.clone());
        }
        if depth < 10 && *budget > 0 {
            if let Ok(mut child) = unsafe { walker.GetFirstChildElement(elem) } {
                loop {
                    if let Some(found) = find_element_in_tree(&child, walker, target_pid, wanted, depth + 1, budget) {
                        return Some(found);
                    }
                    match unsafe { walker.GetNextSiblingElement(&child) } {
                        Ok(next) => child = next,
                        Err(_) => break,
                    }
                }
            }
        }
        None
    }

    impl Accessibility for WinUiaBackend {
        fn tree(
            &mut self,
            target: TargetBinding,
            region: [f64; 4],
            frame: [u32; 2],
        ) -> Result<Vec<AxNode>, String> {
            if self.probe.start_time(target.pid) != Some(target.start_time) {
                return Err("no_target_app".into());
            }
            let uia = create_uia()?;
            let walker = unsafe { uia.ControlViewWalker() }
                .map_err(|e| format!("ControlViewWalker failed: {e}"))?;
            let windows = crate::proc::enumerate_top_level_windows(&self.probe);
            let mut budget = self.max_nodes;
            let mut nodes = Vec::new();
            let start = |pid: u32| self.probe.start_time(pid);

            for win in windows.into_iter().filter(|w| w.info.owner == target) {
                if budget == 0 {
                    break;
                }
                let hwnd = HWND(win.hwnd as *mut c_void);
                if let Ok(root) = unsafe { uia.ElementFromHandle(hwnd) } {
                    if let Some(uia_el) = read_uia_node(
                        &root,
                        &walker,
                        target.pid,
                        region,
                        frame,
                        0,
                        self.max_depth,
                        &mut budget,
                    ) {
                        nodes.push(to_ax(&uia_el, &start));
                    }
                }
            }
            Ok(nodes)
        }

        fn act(
            &mut self,
            target: TargetBinding,
            element: &AxElement,
            action: &AxAction,
        ) -> Result<&'static str, String> {
            if self.probe.start_time(target.pid) != Some(target.start_time) {
                return Err("no_target_app".into());
            }
            let uia = create_uia()?;
            let walker = unsafe { uia.ControlViewWalker() }
                .map_err(|e| format!("ControlViewWalker failed: {e}"))?;
            let windows = crate::proc::enumerate_top_level_windows(&self.probe);
            let mut budget = self.max_nodes;
            let mut found = None;
            for win in windows.into_iter().filter(|w| w.info.owner == target) {
                let hwnd = HWND(win.hwnd as *mut c_void);
                if let Ok(root) = unsafe { uia.ElementFromHandle(hwnd) } {
                    if let Some(el) = find_element_in_tree(&root, &walker, target.pid, element, 0, &mut budget) {
                        found = Some(el);
                        break;
                    }
                }
            }
            let el = found.ok_or_else(|| "stale_target".to_string())?;
            let pid = unsafe { el.CurrentProcessId().unwrap_or(0) } as u32;
            if pid != target.pid || self.probe.start_time(pid) != Some(target.start_time) {
                return Err("off_target_element".into());
            }
            if !unsafe { el.CurrentIsEnabled().map(|b| b.as_bool()).unwrap_or(false) } {
                return Err("element_disabled".into());
            }

            match action {
                AxAction::Focus => {
                    unsafe { el.SetFocus() }.map_err(|e| format!("UIA SetFocus failed: {e}"))?;
                    Ok("ax-focus")
                }
                AxAction::Press => {
                    if let Ok(pat) = unsafe { el.GetCurrentPattern(UIA_InvokePatternId) }
                        && let Ok(inv) = pat.cast::<IUIAutomationInvokePattern>()
                    {
                        unsafe { inv.Invoke() }.map_err(|e| format!("UIA Invoke failed: {e}"))?;
                        return Ok("ax-press");
                    }
                    if let Ok(pat) = unsafe { el.GetCurrentPattern(UIA_TogglePatternId) }
                        && let Ok(tog) = pat.cast::<IUIAutomationTogglePattern>()
                    {
                        unsafe { tog.Toggle() }.map_err(|e| format!("UIA Toggle failed: {e}"))?;
                        return Ok("ax-press");
                    }
                    if let Ok(pat) = unsafe { el.GetCurrentPattern(UIA_SelectionItemPatternId) }
                        && let Ok(sel) = pat.cast::<IUIAutomationSelectionItemPattern>()
                    {
                        unsafe { sel.Select() }.map_err(|e| format!("UIA Select failed: {e}"))?;
                        return Ok("ax-press");
                    }
                    unsafe { el.SetFocus() }.map_err(|e| format!("UIA SetFocus fallback failed: {e}"))?;
                    Ok("ax-focus")
                }
                AxAction::Insert(text) => {
                    if unsafe { el.CurrentIsPassword().map(|b| b.as_bool()).unwrap_or(false) } {
                        return Err("off_target_element".into());
                    }
                    let pat = unsafe { el.GetCurrentPattern(UIA_ValuePatternId) }
                        .map_err(|_| "element does not support ValuePattern".to_string())?;
                    let vp = pat
                        .cast::<IUIAutomationValuePattern>()
                        .map_err(|_| "IUIAutomationValuePattern cast failed".to_string())?;
                    let bstr = BSTR::from(text.as_str());
                    unsafe { vp.SetValue(&bstr) }.map_err(|e| format!("UIA SetValue failed: {e}"))?;
                    Ok("ax-value")
                }
            }
        }
    }
}

#[cfg(not(windows))]
impl Accessibility for WinUiaBackend {
    fn tree(
        &mut self,
        _target: TargetBinding,
        _region: [f64; 4],
        _frame: [u32; 2],
    ) -> Result<Vec<AxNode>, String> {
        Err("WinUiaBackend requires Windows".into())
    }

    fn act(
        &mut self,
        _target: TargetBinding,
        _element: &AxElement,
        _action: &AxAction,
    ) -> Result<&'static str, String> {
        Err("WinUiaBackend requires Windows".into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use freefall_client_core::privacy::element_table;

    #[test]
    fn maps_controls_and_never_lists_password_fields_or_other_processes() {
        let me = TargetBinding { pid: 10, start_time: 99 };
        let el = |control_type, name: &str, pid, rect| UiaElement {
            control_type,
            name: name.into(),
            is_enabled: true,
            process_id: pid,
            rect,
            ..Default::default()
        };
        let mut pw = el(control::EDIT, "Password", 10, [0, 40, 100, 20]);
        pw.is_password = true;
        pw.value = Some("hunter2".into());
        let mut window = el(control::WINDOW, "Sign in", 10, [0, 0, 400, 300]);
        window.children = vec![
            el(control::EDIT, "User", 10, [0, 10, 100, 20]),
            pw,
            el(control::BUTTON, "OK", 10, [0, 80, 50, 20]),
            el(control::BUTTON, "Injected", 11, [0, 120, 50, 20]),
        ];
        let start = |pid: u32| Some(if pid == 10 { 99 } else { 1 });
        let node = to_ax(&window, &start);
        assert_eq!(node.children[1].value, None);
        let (table, _) = element_table(&[node], me, [400, 300]);
        let names: Vec<_> = table.iter().map(|e| (e.role.as_str(), e.title.clone().unwrap())).collect();
        assert_eq!(names, vec![("field", "User".to_string()), ("button", "OK".to_string())]);
        assert_eq!(role(control::SPLIT_BUTTON), "button");
        assert_eq!(role(12345), "group");
    }

    #[test]
    fn maps_global_uia_rect_to_frame_pixels_and_matches_elements() {
        let mapped = map_rect_to_frame([100, 50, 300, 150], [0.0, 0.0, 1000.0, 500.0], [500, 250]);
        assert_eq!(mapped, [50, 25, 100, 50]);

        let cand = UiaElement {
            control_type: control::BUTTON,
            name: "Submit".into(),
            automation_id: "btn-submit".into(),
            rect: [50, 25, 100, 50],
            ..Default::default()
        };
        let wanted = AxElement {
            n: Some(1),
            role: "button".into(),
            title: Some("Submit".into()),
            label: None,
            placeholder: None,
            id: Some("btn-submit".into()),
            value: None,
            enabled: Some(true),
            x: 50,
            y: 25,
            w: 100,
            h: 50,
        };
        assert!(matches_ax_element(&cand, &wanted));
    }
}
