import Foundation

/// 界面文案。键是简体中文，英文放在 en.lproj。其他语言回退到英文。
/// 找不到翻译时仍显示简体，避免界面露出内部键名。
enum L10n {
    static func t(_ key: String, _ args: CVarArg...) -> String {
        let format = Bundle.main.localizedString(forKey: key, value: key, table: nil)
        guard !args.isEmpty else { return format }
        return String(format: format, locale: Locale.current, arguments: args)
    }
}
