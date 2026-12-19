// Opt-in, ephemeral WebKit runner for the synthetic loopback server.
import WebKit

let args = CommandLine.arguments
let url = URL(string: args[1])!
precondition(url.scheme == "http" && url.host == "127.0.0.1")
let app = NSApplication.shared
let source = try String(contentsOfFile: args[3], encoding: .utf8)
let configuration = WKWebViewConfiguration()
configuration.websiteDataStore = .nonPersistent()
if #available(macOS 14, *) { configuration.preferences.inactiveSchedulingPolicy = .none }
let view = WKWebView(frame: CGRect(x: 0, y: 0, width: Int(args[2])!, height: 844), configuration: configuration)

class Navigation: NSObject, WKNavigationDelegate {
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        decisionHandler(action.request.url == url ? .allow : .cancel)
    }
    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        print(error)
        exit(3)
    }
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        print("Web content process stopped")
        exit(4)
    }
    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        webView.callAsyncJavaScript(source, arguments: [:], in: nil, in: .page) { result in
            switch result {
            case .success(let value):
                print(value)
                exit(0)
            case .failure(let error):
                print((error as NSError).userInfo)
                exit(1)
            }
        }
    }
}

let navigation = Navigation()
view.navigationDelegate = navigation
view.load(URLRequest(url: url))
DispatchQueue.main.asyncAfter(deadline: .now() + 22) {
    view.evaluateJavaScript("document.body.innerText.slice(-300)") { value, _ in print(value as Any); exit(2) }
}
app.run()
