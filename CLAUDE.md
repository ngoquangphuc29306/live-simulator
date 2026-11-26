@AGENTS.md

# CLAUDE.md — quy tắc riêng cho Claude Code

Quy tắc chung nằm ở `AGENTS.md` (đã import ở trên). File này chỉ thêm cách Claude Code làm việc trong repo.

## Skill dùng chung

`.claude/settings.json` bật sẵn plugin cho cả nhóm: **superpowers**, **mattpocock-skills**, **ponytail**, **langchain-skills**. Mở Claude Code trong repo → chấp nhận "trust" và cài các plugin được hỏi (hoặc `/plugin` để cài tay). Ponytail mặc định bật: làm thay đổi nhỏ nhất đủ yêu cầu.

Skill nằm sẵn trong repo (`.claude/skills/`, tự nạp, không cần cài): `context-fundamentals`, `evaluation`, `harness-engineering`, `mcp-builder`, `memory-systems`, `project-development`, `tool-design`. Dùng để tham khảo khi làm Agent (B4–B9), không dùng để thiết kế lại.

## Trước khi code

1. Hỏi người dùng Task ID nếu chưa có. Đọc đúng mục task đó trong `docs/team/TASKS.md`: owner, dependency, file được sửa, interface, acceptance, test command, branch.
2. Kiểm `docs/team/OWNERSHIP.md`: mọi file định sửa phải thuộc owner của task.
3. Đọc mục plan và spec mà task tham chiếu; nếu task đụng Agent API, đọc phần liên quan của `docs/contract/agent-api-examples.json`.
4. Đọc code đang có ở module đó (và test của nó) trước khi viết. Có rồi thì dùng lại, không viết lại.
5. Kiểm dependency của task: chưa xong thì làm với mock đúng contract (`AGENTS.md` mục 7). Không mock được → dừng, báo blocker, không tự chế interface.

## Trong khi code

- Được dùng skill Superpowers để **thực thi** (test-driven-development, systematic-debugging, verification-before-completion, executing-plans, requesting-code-review).
- **Không** dùng brainstorming, không thiết kế lại, không mở lại quyết định đã duyệt trong spec/plan/contract.
- Code mâu thuẫn tài liệu, hoặc plan sai/thiếu → dừng phần đó, báo người dùng kèm file:dòng, đề xuất ngắn; không tự sửa spec, plan, contract.
- Không sửa file của người khác khi chưa có đồng ý; cần thay đổi → soạn sẵn nội dung yêu cầu để người dùng gửi owner.
- Subagent (nếu dùng) chạy model `sonnet`.
- Commit sau mỗi bước có test xanh, theo quy ước commit ở `AGENTS.md`. Không push, không mở PR, không merge khi người dùng chưa bảo.
- Không đọc, in hay ghi giá trị trong `.env`.

## Trước khi báo xong

1. Chạy test command của task và test của cả module; đọc kết quả thật.
2. Đối chiếu từng acceptance criteria — cái nào chưa kiểm được thì nói rõ.
3. Không đổi status thành `DONE` khi thiếu bằng chứng.

## Báo cáo sau mỗi task

```
Task: <ID> — <tên>
Files changed: <danh sách>
Tests: <lệnh> → <kết quả: x passed / y failed>
Acceptance: <từng tiêu chí: đạt / chưa / chưa kiểm được + lý do>
Blockers: <không có | task/người chặn, đang mock gì>
Integration notes: <migration, biến env mới, endpoint mới, việc owner khác cần làm, thứ tự merge>
```
