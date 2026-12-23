package main

import (
	"regexp"
	"strings"
	"unicode/utf8"
)

// The native gate must work without a Python process. Inspect the committed
// base-to-head patch, including removed lines. Unchanged context is not evidence
// of a behavior change. Never trust a risk label supplied with the review.
var (
	revisionHash  = regexp.MustCompile("^[0-9a-f]{40}([0-9a-f]{24})?$")
	camelBoundary = regexp.MustCompile("([a-z0-9])([A-Z])")
	highImpact    = regexp.MustCompile("(?i)(^|[^a-z])(" +
		"databases?|db|data|storage|sql(ite[0-9]*)?|migrat[a-z]*|persist[a-z]*|ledger|writes?|writing|wrote|saved?|saving|prefs|preferences|user defaults|localstorage|indexeddb|" +
		"insert|upsert|truncate|state|transactions?|atomic|fsync|owner|uid|gid|deny|forbid|threads?|threading|worker pool|file mode|open (sync|write|file)|append sync|" +
		"admins?|administrators?|superusers?|roles?|privileges?|acl|rbac|access|authz|allowlist|denylist|allow all|is[ _](allowed|staff|root)|can[ _](edit|view|manage)|" +
		"login|jwt|grant(ed)?|file output stream|set item|append file|create file|permissions?|auth(enticated|enticate|entication|orize|orized|ization)?|oauth|credentials?|passwords?|secrets?|tokens?|revoked?|signing|chmod|chown|sudo|" +
		"concurr[a-z]*|mutex|(dead|un|f)?lock(ed|s|ing)?|race|semaphore|compare and swap|dispatch(er|ing)?|deliver(y|ies|ed)?|fork(ed|ing)?|receipts?|workflow|handoff|" +
		"restored?|recover(y|ed)?|rollback|resumed?|backups?|cleanup|prune|delet(e|ed|ion|ing)|remov(e|ed|al|ing)|unlink|rmtree|rmdir|rm|git[ ]+(push|reset --hard|clean)|publish|payments?|drop table|update[[:space:]]+[[:word:]]+[[:space:]]+set)([^a-z]|$)|" +
		"数据|写入|写盘|持久化|迁移|存储|存档|保存(进度|记录|状态|文件)|丢失状态|状态(机|写|变更|转移|丢失|损失|覆盖|恢复|不一致|错乱)|落盘|写文件|覆盖文件|替换文件|读写|鉴权|鉴别身份|身份验证|鉴别权限|管理员|提权|越权|权限|授权|凭据|密钥|签名材料|访问控制|并发|互斥|事务|死锁|加锁|解锁|竞态|投递|派单|分叉|换班|回执|恢复|备份|回滚|清理|删除|回收|跨天|跨日|跨午夜|次日(重启|重新打开)|外发|对外发布|付费")
	pendingChoice    = regexp.MustCompile("(?i)等待用户|待用户|需(要)?用户(先)?(决定|确认|批准|选择|授权)|等我(确认|批准|选择)|先问我|先别|先不要|未经(我|用户)(同意|批准|允许)|未授权|超出(本次|当前)?(授权|任务)?范围|权限(不足|不够|已?撤销|失效)|user (choice|decision|approval|consent|permission) (required|pending)|wait for my |ask me (before|first)|do not (change|edit|modify|start)|requires? (the )?user (choice|decision|approval|consent|permission)|permission denied|not authorized|outside (the )?(authorized )?scope")
	behaviorChange   = regexp.MustCompile(`(?i)\b(if|unless|guard|assert|return|switch|raise|throw|yield|await|async|case|process|thread|future|promise|spawn|taskgroup|executor|goroutine|synchronized|multiprocessing|parallel|coroutine|isolate|eventloop|semaphore)\b|!=|==|&&|\|\||\b(go\s+[\w.]+|replace|rename|move|copy(file|tree)?|put|clear|fopen|run|start|schedule|launch|open)\s*\(|^\s*(cp|mv|install)\s+`)
	executableSource = regexp.MustCompile(`(?i)\.(go|py|js|ts|dart|kt|swift|rs|java|sh|zig|cc|cpp|rb|php|tsx|html|vue)$`)
	functionCall     = regexp.MustCompile(`\b([A-Za-z_]\w*)\s*\(`)
	visualCall       = regexp.MustCompile(`^(Text|Padding|EdgeInsets|SizedBox|Color|Icon|FontWeight|TextStyle|Align|Spacer|Image|Center|Row|Column|Expanded|Container|BoxDecoration|BorderRadius|Offset|Positioned|SafeArea|setState)$`)
)

func sensitive(text string) bool {
	return highImpact.MatchString(camelBoundary.ReplaceAllString(text, "${1} ${2}"))
}

func (p repository) changedBehavior(t event) bool {
	base, head := t.str("base"), t.str("head")
	if head == "" || len(t.list("scope")) == 0 && len(t.list("paths")) == 0 {
		return false
	}
	check(revisionHash.MatchString(base) && revisionHash.MatchString(head), "复核版本不完整")
	net := must(command(p.root, "", nil, "diff", "--binary", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color", "--unified=0", base, head, "--").Output())
	if len(net) == 0 || len(net) > 8<<20 || !utf8.Valid(net) {
		return true
	}
	source := false
	for _, name := range append(t.list("scope"), t.list("paths")...) {
		source = source || executableSource.MatchString(name)
	}
	for _, line := range strings.Split(string(net), "\n") {
		if strings.HasPrefix(line, "GIT binary patch") || strings.HasPrefix(line, "Binary files ") || strings.HasPrefix(line, "deleted file mode ") || strings.HasPrefix(line, "old mode ") || strings.HasPrefix(line, "new mode ") || strings.HasPrefix(line, "new file mode ") && line != "new file mode 100644" {
			return true
		}
		if len(line) < 2 || line[0] != '+' && line[0] != '-' {
			continue
		}
		changed := line[1:]
		if sensitive(changed) || behaviorChange.MatchString(changed) {
			return true
		}
		if source {
			for _, call := range functionCall.FindAllStringSubmatch(changed, -1) {
				if !visualCall.MatchString(call[1]) {
					return true
				}
			}
		}
	}
	return false
}
