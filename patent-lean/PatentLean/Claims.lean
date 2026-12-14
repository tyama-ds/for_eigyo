/-
  請求項の論理。
  請求項を「構成要件の集まり」として表し、対象（先行文献・対象製品）が
  すべての構成要件を備えるか（オールエレメントルール）を判定する。

  従属項は引用する請求項の構成要件を引き継ぐ。「請求項1又は2に記載の…」のように
  複数の請求項を引用する従属項（多項従属）は、引用先ごとの択一として読む。
  つまり従属項を充足するとは、
      自分の構成要件をすべて備え、かつ、引用する請求項のどれか 1 つを充足する
  ことである。この読み方で判定する手続き `judgeAll` について、次を証明してある。

  ・`judgeAll_eq_expand`  … 手続きの答えは、従属関係をすべて展開した請求項
                            （択一ごとの構成要件の一覧）にオールエレメントルールを当てた結果と一致する
  ・`judge_parent`        … 従属項を充足する対象は、引用する請求項のどれかを充足する
  ・`not_judge_child`     … 引用する請求項をどれも充足しない対象は、従属項も充足しない
                            （独立項が非充足なら、その従属項は検討するまでもなく非充足）
  ・`novel_child`         … 引用する請求項がどの文献にも開示されていなければ、従属項も開示されていない
  ・`judge_mono`          … 対象の特徴が増えても、充足していた請求項は充足のまま
  ・`judgeAll_mono`       … 構成要件の判断を「なし」から「あり」に変えても（人の上書きを含む）、
                            充足だった請求項が非充足に変わることはない
-/
namespace PatentLean.Claims

/-- 請求項。`elements` はその請求項が自分で加える構成要件、`parents` は引用する請求項。 -/
structure Claim where
  num : Nat
  parents : List Nat := []
  elements : List String := []
  text : String := ""
  deriving Repr, Inhabited

/-! ### 判定の手続き -/

/-- 判定済みの請求項の中から番号で引く。無ければ「非充足」。 -/
def lookupOk (env : List (Nat × Bool)) (n : Nat) : Bool :=
  match env.find? (fun r => r.1 == n) with
  | some r => r.2
  | none => false

/-- 請求項 1 件の判定：自分の構成要件をすべて備え、引用する請求項のどれかを充足する。
    `has e` は対象が構成要件 `e` を備えるかどうか。 -/
def judgeOne (has : String → Bool) (env : List (Nat × Bool)) (c : Claim) : Bool :=
  c.elements.all has && (c.parents.isEmpty || c.parents.any (lookupOk env))

/-- 番号順に判定する。 -/
def judgeAll (has : String → Bool) (cs : List Claim) : List (Nat × Bool) :=
  cs.foldl (fun env c => env ++ [(c.num, judgeOne has env c)]) []

/-! ### 従属関係を展開した請求項（判定の意味を決める基準） -/

/-- 展開済みの請求項の中から番号で引く。 -/
def altsOf (env : List (Nat × List (List String))) (n : Nat) : List (List String) :=
  match env.find? (fun r => r.1 == n) with
  | some r => r.2
  | none => []

/-- 請求項 1 件を展開する。引用先の択一それぞれに、自分の構成要件を足す。 -/
def expandOne (env : List (Nat × List (List String))) (c : Claim) : List (List String) :=
  if c.parents.isEmpty then [c.elements]
  else c.parents.flatMap fun p => (altsOf env p).map (· ++ c.elements)

def expandAll (cs : List Claim) : List (Nat × List (List String)) :=
  cs.foldl (fun env c => env ++ [(c.num, expandOne env c)]) []

/-- オールエレメントルール：択一のどれかについて、構成要件をすべて備える。 -/
def satAlts (has : String → Bool) (alts : List (List String)) : Bool :=
  alts.any (·.all has)

/-! ### 手続きと基準の一致 -/

private theorem any_and_right {α : Type} (l : List α) (f : α → Bool) (b : Bool) :
    l.any (fun x => f x && b) = (l.any f && b) := by
  induction l with
  | nil => simp
  | cons x xs ih =>
    simp only [List.any_cons, ih]
    cases f x <;> cases b <;> simp

/-- 1 件ぶん：引用先の判定が展開した基準と合っていれば、この請求項の判定も合う。 -/
theorem judgeOne_eq_expand (has : String → Bool) (envB : List (Nat × Bool))
    (envA : List (Nat × List (List String))) (c : Claim)
    (h : ∀ n, lookupOk envB n = satAlts has (altsOf envA n)) :
    judgeOne has envB c = satAlts has (expandOne envA c) := by
  unfold judgeOne expandOne
  by_cases hp : c.parents.isEmpty
  · simp [hp, satAlts]
  · have hany : c.parents.any (lookupOk envB) = c.parents.any (fun p => satAlts has (altsOf envA p)) := by
      congr 1
      funext n
      exact h n
    simp only [hp, Bool.false_or, if_false, hany, satAlts, List.any_flatMap, List.any_map,
      Function.comp_def, List.all_append, any_and_right, Bool.false_eq_true]
    exact Bool.and_comm _ _

private def Inv (has : String → Bool) (envB : List (Nat × Bool))
    (envA : List (Nat × List (List String))) : Prop :=
  ∀ n, (lookupOk envB n = satAlts has (altsOf envA n)) ∧
    ((envB.find? (fun r => r.1 == n)).isSome = (envA.find? (fun r => r.1 == n)).isSome)

private theorem inv_step (has : String → Bool) (envB : List (Nat × Bool))
    (envA : List (Nat × List (List String))) (c : Claim) (h : Inv has envB envA) :
    Inv has (envB ++ [(c.num, judgeOne has envB c)]) (envA ++ [(c.num, expandOne envA c)]) := by
  intro n
  have hn := h n
  have hc := judgeOne_eq_expand has envB envA c (fun m => (h m).1)
  unfold lookupOk altsOf at hn ⊢
  rw [List.find?_append, List.find?_append]
  cases hb : envB.find? (fun r => r.1 == n) <;> cases ha : envA.find? (fun r => r.1 == n)
  · by_cases hk : c.num == n <;> simp [hk, hc, satAlts]
  · rw [hb, ha] at hn; simp at hn
  · rw [hb, ha] at hn; simp at hn
  · rw [hb, ha] at hn; simpa using hn.1

private theorem inv_fold (has : String → Bool) (cs : List Claim) :
    ∀ (envB : List (Nat × Bool)) (envA : List (Nat × List (List String))), Inv has envB envA →
      Inv has (cs.foldl (fun env c => env ++ [(c.num, judgeOne has env c)]) envB)
              (cs.foldl (fun env c => env ++ [(c.num, expandOne env c)]) envA) := by
  induction cs with
  | nil => intro envB envA h; exact h
  | cons c cs ih =>
    intro envB envA h
    simp only [List.foldl_cons]
    exact ih _ _ (inv_step has envB envA c h)

/-- 手続きの答えは、従属関係をすべて展開した請求項にオールエレメントルールを当てた結果と一致する。 -/
theorem judgeAll_eq_expand (has : String → Bool) (cs : List Claim) (n : Nat) :
    lookupOk (judgeAll has cs) n = satAlts has (altsOf (expandAll cs) n) := by
  have h := inv_fold has cs [] [] (by intro m; simp [lookupOk, altsOf, satAlts])
  exact (h n).1

/-! ### 従属関係から出てくる性質 -/

/-- 従属項を充足する対象は、自分の構成要件をすべて備える。 -/
theorem judge_own (has : String → Bool) (env : List (Nat × Bool)) (c : Claim)
    (h : judgeOne has env c = true) : c.elements.all has = true := by
  simp only [judgeOne, Bool.and_eq_true] at h
  exact h.1

/-- 従属項を充足する対象は、引用する請求項のどれかを充足する。 -/
theorem judge_parent (has : String → Bool) (env : List (Nat × Bool)) (c : Claim)
    (hdep : c.parents ≠ []) (h : judgeOne has env c = true) :
    ∃ p, p ∈ c.parents ∧ lookupOk env p = true := by
  simp only [judgeOne, Bool.and_eq_true, Bool.or_eq_true, List.isEmpty_iff, List.any_eq_true] at h
  rcases h.2 with h0 | h1
  · exact absurd h0 hdep
  · exact h1

/-- 引用する請求項をどれも充足しない対象は、従属項も充足しない。 -/
theorem not_judge_child (has : String → Bool) (env : List (Nat × Bool)) (c : Claim)
    (hdep : c.parents ≠ []) (h : ∀ p, p ∈ c.parents → lookupOk env p = false) :
    judgeOne has env c = false := by
  cases hc : judgeOne has env c with
  | false => rfl
  | true =>
    obtain ⟨p, hp, hok⟩ := judge_parent has env c hdep hc
    rw [h p hp] at hok
    cases hok

/-- 文献の集まりに対する新規性：どの 1 件も、その請求項を開示していない。
    `verdicts d` は文献 `d` についての判定済みの一覧。 -/
def novel {α : Type} (verdicts : α → List (Nat × Bool)) (docs : List α) (n : Nat) : Bool :=
  docs.all fun d => !lookupOk (verdicts d) n

/-- 引用する請求項がどの文献にも開示されていなければ、従属項もどの文献にも開示されていない。 -/
theorem novel_child {α : Type} (discloses : α → String → Bool) (envs : α → List (Nat × Bool))
    (docs : List α) (c : Claim) (hdep : c.parents ≠ [])
    (h : ∀ p, p ∈ c.parents → novel envs docs p = true) :
    docs.all (fun d => !judgeOne (discloses d) (envs d) c) = true := by
  simp only [List.all_eq_true, Bool.not_eq_true']
  intro d hd
  apply not_judge_child (discloses d) (envs d) c hdep
  intro p hp
  have := h p hp
  simp only [novel, List.all_eq_true, Bool.not_eq_true'] at this
  exact this d hd

/-- 対象の特徴が増え、引用先の判定も悪くならなければ、充足していた請求項は充足のまま。 -/
theorem judge_mono (has has' : String → Bool) (env env' : List (Nat × Bool)) (c : Claim)
    (hle : ∀ e, has e = true → has' e = true)
    (henv : ∀ n, lookupOk env n = true → lookupOk env' n = true)
    (h : judgeOne has env c = true) : judgeOne has' env' c = true := by
  simp only [judgeOne, Bool.and_eq_true, Bool.or_eq_true, List.all_eq_true, List.any_eq_true] at h ⊢
  refine ⟨fun e he => hle e (h.1 e he), ?_⟩
  rcases h.2 with h0 | ⟨p, hp, hok⟩
  · exact Or.inl h0
  · exact Or.inr ⟨p, hp, henv p hok⟩

/-- オールエレメントルールは、備える構成要件が増える向きに単調。 -/
theorem satAlts_mono (has has' : String → Bool) (alts : List (List String))
    (hle : ∀ e, has e = true → has' e = true) (h : satAlts has alts = true) :
    satAlts has' alts = true := by
  simp only [satAlts, List.any_eq_true, List.all_eq_true] at h ⊢
  obtain ⟨a, ha, hall⟩ := h
  exact ⟨a, ha, fun e he => hle e (hall e he)⟩

/-- 請求項全体について：構成要件の判断を「なし」から「あり」に変えても、
    充足だった請求項が非充足に変わることはない。
    （逆向きに読めば、「あり」を「なし」に変えても、非充足だった請求項が充足に変わることはない。） -/
theorem judgeAll_mono (has has' : String → Bool) (cs : List Claim) (n : Nat)
    (hle : ∀ e, has e = true → has' e = true) (h : lookupOk (judgeAll has cs) n = true) :
    lookupOk (judgeAll has' cs) n = true := by
  rw [judgeAll_eq_expand] at h ⊢
  exact satAlts_mono has has' _ hle h

/-! ### 表示・順位づけ用 -/

/-- いちばん構成要件の少ない読み方（多項従属では、構成要件が最少の引用先をたどる）。 -/
def shortestAll (cs : List Claim) : List (Nat × List String) :=
  cs.foldl (fun env c =>
    let fromParents := c.parents.filterMap fun p => (env.find? (fun r => r.1 == p)).map (·.2)
    let best := fromParents.foldl
      (fun (b : Option (List String)) a => match b with
        | some x => if a.length < x.length then some a else some x
        | none => some a) none
    env ++ [(c.num, best.getD [] ++ c.elements)]) []

def shortest (cs : List Claim) (n : Nat) : List String :=
  match (shortestAll cs).find? (fun r => r.1 == n) with
  | some r => r.2
  | none => []

end PatentLean.Claims
