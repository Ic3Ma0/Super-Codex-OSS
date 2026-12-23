package main

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strings"
	"unicode/utf8"
)

type words map[string]bool

func fields(s string) words {
	out := words{}
	for _, w := range strings.Fields(s) {
		out[w] = true
	}
	return out
}
func commonWords(a, b words) []string {
	out := []string{}
	for w := range a {
		if b[w] {
			out = append(out, w)
		}
	}
	sort.Strings(out)
	return out
}

var filler = regexp.MustCompile("用户要求|功能开发|优化调整|修复问题|继续优化|界面优化")
var topicWords = regexp.MustCompile("[a-z0-9]{3,}|[一-龥]+")
var ignored = fields("优化 全局 调整 功能 开发 修复 用户 更新 新增 修改 继续 记录 页面 界面 显示 布局 支持 问题 增加 当前 实现 设计 原型 效果 细节 测试 完成 操作 数据 app test")

func topics(s string, mobile bool) words {
	out := words{}
	for _, w := range topicWords.FindAllString(strings.ToLower(filler.ReplaceAllString(s, " ")), -1) {
		r := []rune(w)
		if r[0] < '一' {
			out[w] = true
			continue
		}
		for size := 2; size <= 4; size++ {
			for i := size; i <= len(r); i++ {
				out[string(r[i-size:i])] = true
			}
		}
	}
	for w := range ignored {
		delete(out, w)
	}
	if mobile {
		delete(out, "mobile")
		delete(out, "应用")
	}
	return out
}

var generic = fields("lib test tools assets design docs index app main common shared utils widget widgets models src data")

func modules(paths []string) words {
	out := words{}
	for _, p := range paths {
		parts := strings.Split(p, "/")
		base := parts[len(parts)-1]
		parts[len(parts)-1] = strings.TrimSuffix(base, filepath.Ext(base))
		if len(parts) > 1 {
			parts = parts[1:]
		}
		for _, part := range parts {
			name := strings.TrimSuffix(strings.TrimPrefix(strings.ReplaceAll(strings.ToLower(part), "-", "_"), "test_"), "_test")
			if !generic[name] {
				out[name] = true
			}
		}
	}
	return out
}
func category(paths []string, mobile bool) string {
	src := fields("src lib test tests assets")
	if mobile {
		src = fields("lib assets android ios pubspec.yaml pubspec.lock test integration_test")
	}
	roots := words{}
	docs := true
	for _, p := range paths {
		k := strings.ToLower(strings.Split(p, "/")[0])
		if src[k] {
			return "app"
		}
		roots[k] = true
		ext := strings.ToLower(filepath.Ext(p))
		if k != "docs" && ext != ".md" && ext != ".rst" {
			docs = false
		}
	}
	for _, kind := range []string{"tools", "design"} {
		ok := roots[kind]
		allowed := fields("docs claude.md agents.md readme.md glossary.md review.md " + kind)
		for k := range roots {
			ok = ok && allowed[k]
		}
		if ok {
			return kind
		}
	}
	if docs {
		return "docs"
	}
	return "other"
}
func useful(paths []string, mobile bool) []string {
	names := fields("readme.md glossary.md claude.md agents.md")
	if mobile {
		names = fields("readme.md glossary.md claude.md agents.md pubspec.yaml pubspec.lock main.dart")
	}
	var out []string
	for _, p := range paths {
		if names[strings.ToLower(filepath.Base(p))] || mobile && (strings.HasPrefix(p, "assets/brand/") || strings.HasPrefix(p, "assets/fonts/")) {
			continue
		}
		out = append(out, p)
	}
	return out
}

type evidence struct {
	Provisional bool     `json:"provisional"`
	Files       []string `json:"files"`
	Modules     []string `json:"modules"`
	Topics      []string `json:"topics"`
	Risks       []string `json:"risks"`
	Score       int      `json:"score"`
}

func measure(t Task, scope []string, goal string, mobile bool) evidence {
	provisional := (t.State == "running" || t.State == "blocked") && len(t.Paths) == 0
	paths := t.Paths
	if provisional {
		paths = t.Scope
	}
	actual, want := useful(paths, mobile), useful(scope, mobile)
	hits := []string{}
	related, exact := false, false
	for _, p := range want {
		if slices.Contains(actual, p) {
			if !provisional || filepath.Ext(p) != "" {
				if !slices.Contains(hits, p) {
					hits = append(hits, p)
				}
			}
			if !fields("tools lib test design assets")[p] {
				exact = true
			}
		}
		if strings.Contains(p, "/") {
			for _, a := range actual {
				x, y := strings.ToLower(p), strings.ToLower(a)
				if under(x, y) || under(y, x) {
					related = true
				}
			}
		}
	}
	sort.Strings(hits)
	shared := commonWords(modules(actual), modules(want))
	terms := commonWords(topics(goal, mobile), topics(t.Goal+" "+t.ID, mobile))
	sort.SliceStable(terms, func(i, j int) bool { return utf8.RuneCountInString(terms[i]) > utf8.RuneCountInString(terms[j]) })
	risks := []string{}
	if len(paths) == 0 {
		paths = t.Scope
	}
	if category(paths, mobile) != category(scope, mobile) {
		risks = append(risks, "跨类型")
	}
	broad := len(actual) >= 8 && len(hits) <= 1
	if !(len(hits) > 0 && !broad || len(terms) > 0 && (len(shared) > 0 || related || provisional && exact)) {
		risks = append(risks, "缺少文件与主题关联")
	}
	if len(hits) == 1 && len(terms) == 0 {
		risks = append(risks, "仅单文件重叠，主题未确认")
	}
	if len(want) == 0 {
		risks = append(risks, "仅公共资源")
	}
	weight := 10
	if broad {
		weight = 4
	}
	score := weight*min(len(hits), 3) + 5*min(len(shared), 2) + min(len(terms), 6)
	strong := len(terms) > 0 && utf8.RuneCountInString(terms[0]) >= 3
	if strong {
		score += 3
	}
	if len(terms) > 0 && related {
		score++
	}
	if len(hits) == 0 && len(shared) == 0 && !related && !strong && len(terms) < 2 {
		score = 0
	}
	return evidence{provisional, hits[:min(len(hits), 5)], shared[:min(len(shared), 5)], terms[:min(len(terms), 6)], risks, score}
}
func candidates(items []event, goal string, scope []string, prefix string, batch bool) error {
	for _, p := range scope {
		if !filepath.IsLocal(p) || p == "." || filepath.Clean(p) != p {
			return errors.New("范围无效")
		}
	}
	type match struct {
		evidence
		ID       string `json:"id"`
		Decision string `json:"decision"`
	}
	all := map[string]evidence{}
	ranked := []match{}
	for _, item := range items {
		var t Task
		raw, _ := json.Marshal(item)
		if e := json.Unmarshal(raw, &t); e != nil {
			return e
		}
		if t.State == "cancel" || t.Thread == "" || len(t.Scope) == 0 {
			continue
		}
		info := measure(t, scope, goal, prefix == "mobile")
		all[t.ID] = info
		if info.Score > 0 {
			ranked = append(ranked, match{info, t.ID, "人工核对"})
		}
	}
	if batch {
		return json.NewEncoder(os.Stdout).Encode(map[string]any{"items": items, "scores": all})
	}
	sort.SliceStable(ranked, func(i, j int) bool { return ranked[i].Score > ranked[j].Score })
	return json.NewEncoder(os.Stdout).Encode(ranked)
}
