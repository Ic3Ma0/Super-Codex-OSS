package main

import (
	"database/sql"
	"regexp"
	"sort"
	"strings"
)

// Project vocabulary links concepts, never record IDs or conclusions.
type link struct {
	pattern *regexp.Regexp
	topics  string
}

func group(expr, topics string) link { return link{regexp.MustCompile("(?i)" + expr), topics} }

var mobileVocabulary = []link{
	group("页面|界面|主题|配色|外观|明暗|浅色|深色|弹层|design.system|lib/", "全局外观"),
	group("总指挥|接班|换班|交接|归档", "换班 归档"),
}

func expand(prefix, q string, scopes []string) []string {
	var x []string
	if prefix == "mobile" {
		for _, g := range mobileVocabulary {
			if g.pattern.MatchString(q + " " + strings.Join(scopes, " ")) {
				x = append(x, strings.Fields(g.topics)...)
			}
		}
	}
	return x
}

var admin = regexp.MustCompile("总指挥|接班|换班|交接|归档|调度|派单|队列")
var visual = regexp.MustCompile("主题|外观|配色|界面|页面|明暗|浅色|深色|弹层|设计系统")

func rank(tx *sql.Tx, ns []*Note, r Request, q map[string]int, extra []string, direct map[string]bool, ts map[string]Task, prefix string) []*Note {
	brief := r.Query == "" && len(r.Scopes) == 0
	ops := admin.MatchString(r.Query)
	for _, n := range ns {
		n.Layer = map[string]string{"decision": "决定", "reject": "否决", "rule": "规范", "lesson": "经验", "choice": "选型", "delivery": "历史", "intent": "在办", "contract": "接口", "component": "组件", "fact": "事实", "hint": "候选"}[n.Kind]
		if n.State == "已归档" || n.State == "已替代" || n.State == "已失效" {
			continue
		}
		if n.Kind == "delivery" && !direct[n.Task] {
			continue
		}
		hits := 0
		topic := terms(n.Topic)
		body := terms(n.Text + " " + n.Why)
		for w := range q {
			if w == "新增" || w == "调整" || w == "优化" || w == "实现" {
				continue
			}
			if w == "3d" && len(q) > 1 {
				continue
			}
			if topic[w] > 0 || (len([]rune(w)) == 1 && strings.Contains(n.Topic, w)) {
				n.Score += 12
				n.Reason = "主题"
			} else if body[w] > 0 {
				hits++
				n.Score += 4
				if n.Reason == "" {
					n.Reason = "正文"
				}
			}
		}
		for _, w := range extra {
			if strings.Contains(n.Topic, w) {
				n.Score += 9
				if n.Reason == "" {
					n.Reason = "关联" + w
				}
			}
		}
		if n.Scope != "*" {
			for _, s := range r.Scopes {
				if under(s, n.Scope) || under(n.Scope, s) {
					// A broad directory is context, not proof of intent.
					if r.Query == "" || (s == n.Scope && strings.Contains(s, ".")) || n.Kind == "contract" || n.Kind == "intent" {
						n.Score += 16
						if n.Reason == "" {
							n.Reason = "范围"
						}
					} else if n.Score > 0 {
						n.Score++
					} else if n.Kind == "decision" || n.Kind == "reject" || n.Kind == "rule" {
						n.Score = 1
						n.Reason = "范围"
					}
					break
				}
			}
		}
		if direct[n.Task] {
			n.Score += 40
			n.Reason = "任务"
		}
		for _, d := range n.Deps {
			if direct[d] {
				n.Score += 15
				n.Reason = "依赖"
				break
			}
		}
		if n.Scope == "*" {
			hard := n.Kind == "rule" || n.Kind == "reject" || n.Kind == "decision"
			applies := true
			if prefix == "mobile" {
				switch {
				case admin.MatchString(n.Topic):
					applies = ops
				case visual.MatchString(n.Topic):
					applies = visual.MatchString(strings.ToLower(r.Query)) || strings.Contains(strings.Join(extra, " "), "全局外观")
				case strings.Contains(n.Topic, "产品"):
					applies = !ops || visual.MatchString(strings.ToLower(r.Query))
					for _, path := range r.Scopes {
						if under(path, "lib") || under(path, "assets") || under(path, "design") {
							applies = true
							break
						}
					}
				}
			}
			if hard && (brief || applies) {
				n.Score += 100
				n.Reason = "全局"
			} else if !applies {
				n.Score = 0
			}
		}
		if n.Score == 4 && n.Reason == "正文" {
			n.Score = 0
		}
		if (hits >= 2 || r.Query != "" && strings.Contains(n.Text, r.Query)) && n.Reason == "正文" && n.Kind == "decision" {
			n.Score += 14
		}
		if n.Kind == "component" && n.Score > 2 {
			n.Score = max(1, n.Score-10)
		}
		if n.Score > 0 && n.Kind == "lesson" {
			n.Score += 8
			if strings.HasPrefix(n.Reason, "关联") {
				n.Score += 5
			}
		}
	}
	for _, n := range ns {
		if n.Score > 0 && n.State == "仅供参考" {
			f := n.Feedback
			n.Score = max(1, n.Score+max(-4, min(4, f["adopt"]+f["verify"]+f["reuse"]-2*f["correct"])))
		}
		if n.Score > 0 && n.State == "有据" && n.Kind == "decision" {
			n.Score += 2
		}
		if strings.Contains(n.State, "漂移") && n.Topic != r.Query {
			n.Score = 0
		}
	}
	connect(ns)
	sort.SliceStable(ns, func(i, j int) bool { return ns[i].Score > ns[j].Score })
	if r.All || r.Detail != "" {
		return ns
	}
	var out []*Note
	for _, n := range ns {
		if n.Score > 0 {
			out = append(out, n)
		}
	}
	return out
}

// Keep one hop. Newly suggested neighbors cannot promote their own neighbors.
func connect(ns []*Note) {
	by := map[string][]*Note{}
	for _, n := range ns {
		n.Heat = "冷"
		if n.Score > 0 {
			n.Heat = "热"
		}
		for _, k := range []string{n.Task, n.Scope, n.File, n.Topic} {
			if k != "" && k != "*" && len(by[k]) < 16 {
				by[k] = append(by[k], n)
			}
		}
	}
	for _, n := range ns {
		seen := map[string]bool{n.ID: true}
		add := func(key, why string) {
			for _, o := range by[key] {
				if seen[o.ID] || len(n.Links) >= 8 {
					continue
				}
				seen[o.ID] = true
				n.Links = append(n.Links, why+" "+o.ID)
				if o.Heat == "热" && o.Score >= 12 && n.Score == 0 && (n.State == "已验收文件" || n.State == "仅供参考") && why != "模块" && why != "任务" {
					n.Score = 1
					n.Reason = why + "关联"
				}
			}
		}
		add(n.Task, "任务")
		add(n.File, "文件")
		add(n.Topic, "主题")
		for _, k := range n.Deps {
			add(k, "依赖")
		}
		add(n.Scope, "模块")
	}
}
