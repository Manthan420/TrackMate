import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import API from "../api/api";

export default function SchedulePage() {
  const navigate = useNavigate();

  const [dashboard, setDashboard] = useState(null);
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [successMessage, setSuccessMessage] = useState("");

  useEffect(() => {
    fetchScheduleDashboard();
  }, []);

  const fetchScheduleDashboard = async () => {
    try {
      setLoading(true);
      setError("");

      const res = await API.get("/schedule/dashboard");
      setDashboard(res.data);
    } catch (err) {
      console.error(err);
      setError(err?.response?.data?.detail || "Failed to load schedule dashboard.");
    } finally {
      setLoading(false);
    }
  };

  const generateAISchedule = async () => {
    try {
      setGenerating(true);
      setError("");
      setSuccessMessage("");

      const res = await API.post("/schedule/generate-ai-week");

      if (res.data?.ai_used) {
        setSuccessMessage("OpenAI generated your dynamic schedule successfully.");
      } else {
        setError(
          res.data?.error ||
            "OpenAI schedule generation failed. No static fallback was created."
        );
      }

      await fetchScheduleDashboard();
    } catch (err) {
      console.error(err);
      setError(err?.response?.data?.detail || "Failed to generate AI schedule.");
    } finally {
      setGenerating(false);
    }
  };

  const submitTodayPlan = async () => {
    try {
      setSubmitting(true);
      setError("");
      setSuccessMessage("");

      const res = await API.post("/schedule/submit-today");

      if (res.data?.submitted) {
        setSuccessMessage(
          res.data.message || "Today schedule submitted and next plan refreshed."
        );
      } else {
        setError(res.data?.message || "Complete or mark missed all today tasks first.");
      }

      await fetchScheduleDashboard();
    } catch (err) {
      console.error(err);
      setError(err?.response?.data?.detail || "Failed to submit today schedule.");
    } finally {
      setSubmitting(false);
    }
  };

  const toggleTask = async (taskId, isToday) => {
    if (!isToday) {
      setError("You can complete only today's tasks.");
      return;
    }

    try {
      setError("");
      setSuccessMessage("");

      await API.patch(`/schedule/task/${taskId}/toggle`);
      await fetchScheduleDashboard();
    } catch (err) {
      console.error(err);
      setError(err?.response?.data?.detail || "Failed to update task.");
    }
  };

  const markMissed = async (taskId, isToday) => {
    if (!isToday) {
      setError("You can mark missed only today's tasks.");
      return;
    }

    try {
      setError("");
      setSuccessMessage("");

      await API.patch(`/schedule/task/${taskId}/missed`);
      await fetchScheduleDashboard();
    } catch (err) {
      console.error(err);
      setError(err?.response?.data?.detail || "Failed to mark task missed.");
    }
  };

  if (loading) {
    return (
      <main className="smart-schedule-page schedule-premium-page">
        <div className="schedule-loader schedule-premium-loader">
          <div className="schedule-loader-line"></div>
          <div className="schedule-loader-line short"></div>
          <p>Loading OpenAI schedule...</p>
        </div>
      </main>
    );
  }

  const stats = dashboard?.stats || {};
  const budget = dashboard?.budget || {};
  const recommendation = dashboard?.ai_recommendation || {};
  const days = dashboard?.days || [];
  const examCountdown = dashboard?.exam_countdown || {};
  const pendingTopics = dashboard?.pending_topics || [];

  return (
    <main className="smart-schedule-page schedule-premium-page">
      <section className="schedule-hero schedule-hero-onebox">
        <div className="schedule-hero-content">
          <div className="schedule-kicker-row">
            <p className="schedule-kicker">Pure OpenAI Dynamic Scheduler</p>

            <span className="schedule-live-pill">
              <i></i>
              Daily plan active
            </span>
          </div>

          <div className="schedule-hero-main">
            <div className="schedule-hero-text">
              <h1>TrackMate Smart Schedule</h1>

              <p className="schedule-subtitle">
                OpenAI builds your daily study and revision plan from completed
                tasks, wrong-answer topics, weak chapters, priority-based revision
                time and exam days left.
              </p>
            </div>

            <div className="schedule-actions schedule-actions-group">
              <button onClick={generateAISchedule} disabled={generating}>
                {generating ? "OpenAI Generating..." : "Generate OpenAI Week Plan"}
              </button>

              <button onClick={() => navigate("/schedule/whole-plan")}>
                Whole Plan
              </button>

              <button onClick={submitTodayPlan} disabled={submitting}>
                {submitting ? "Submitting..." : "Submit Today"}
              </button>
            </div>
          </div>
        </div>
      </section>

      {error && (
        <section className="schedule-alert-box schedule-error">
          <div>
            <strong>Schedule problem</strong>
            <p>{error}</p>
          </div>

          <button type="button" onClick={fetchScheduleDashboard}>
            Try Again
          </button>
        </section>
      )}

      {successMessage && (
        <section className="schedule-alert-box schedule-success">
          <div>
            <strong>Success</strong>
            <p>{successMessage}</p>
          </div>
        </section>
      )}

      <section className="schedule-stat-grid">
        <StatCard
          label="Overall Retention"
          value={`${stats.overall_retention || 0}%`}
          note="Average memory level"
        />

        <StatCard
          label="Weak Topics"
          value={stats.weak_topics || 0}
          note="Added into revision"
        />

        <StatCard
          label="Upcoming Reviews"
          value={stats.upcoming_reviews || 0}
          note="Due today/tomorrow"
        />

        <StatCard
          label="Today Study Time"
          value={`${budget.total_minutes || 0} min`}
          note={`Study ${budget.study_minutes || 0} min • Revision ${
            budget.revision_minutes || 0
          } min`}
        />

        <StatCard
          label="Exam Days Left"
          value={`${examCountdown.exam_day_left ?? 0} days`}
          note="Plan respects exam countdown"
        />
      </section>

      <section className="schedule-main-grid">
        <div className="schedule-left">
          <div className="schedule-section-header schedule-board-head">
            <div>
              <span>3-Day Board</span>

              <h2>3-Day Dynamic Plan</h2>

              <p>
                Yesterday is locked, today can be completed/submitted, and tomorrow
                changes based on today’s progress.
              </p>
            </div>
          </div>

          <div className="day-board">
            {days.length === 0 ? (
              <div className="empty-task empty-task-main">
                <h3>No schedule found</h3>
                <p>Click Generate OpenAI Week Plan to create your smart schedule.</p>
              </div>
            ) : (
              days.map((day, index) => (
                <DayColumn
                  key={day.date}
                  day={day}
                  index={index}
                  onToggle={toggleTask}
                  onMissed={markMissed}
                />
              ))
            )}
          </div>
        </div>

        <aside className="schedule-right">
          <div className="ai-card">
            <span className="ai-badge">AI Recommendation</span>

            <h2>{recommendation.title || "Smart Suggestion"}</h2>

            <p>
              {recommendation.message ||
                "Generate an OpenAI plan to arrange study, revision, catch-up and retest tasks."}
            </p>

            <div className="ai-metrics">
              {recommendation.retention !== undefined &&
                recommendation.retention > 0 && (
                  <span>Retention: {recommendation.retention}%</span>
                )}

              {recommendation.priority_score !== undefined &&
                recommendation.priority_score > 0 && (
                  <span>Priority: {recommendation.priority_score}</span>
                )}

              {recommendation.last_score !== undefined && (
                <span>Last Score: {recommendation.last_score}%</span>
              )}
            </div>

            <button onClick={generateAISchedule} disabled={generating}>
              {generating
                ? "Generating..."
                : recommendation.action || "Generate AI Plan"}
            </button>
          </div>

          <PendingTopicsSidebar pendingTopics={pendingTopics} />

          <div className="logic-card">
            <span className="logic-badge">Logic</span>

            <h3>How OpenAI Schedule Works</h3>

            <ul>
              <li>OpenAI receives topics, completed tasks, missed tasks and exam days left.</li>
              <li>Weak chapters become tomorrow revision work.</li>
              <li>Wrong-answer topics are grouped inside revision blocks.</li>
              <li>Revision time is split using priority score.</li>
              <li>Unfinished work moves daily until Sunday, then goes to pending list.</li>
            </ul>
          </div>
        </aside>
      </section>
    </main>
  );
}

function StatCard({ label, value, note }) {
  return (
    <article className="schedule-stat-card">
      <p>{label}</p>
      <h3>{value}</h3>
      <span>{note}</span>
    </article>
  );
}

function DayColumn({ day, index, onToggle, onMissed }) {
  const localToday = getLocalDateString();
  const isToday = day.date === localToday;

  return (
    <article
      className={`day-column ${day.label?.toLowerCase() || ""} ${
        isToday ? "today-active" : "locked-day"
      }`}
      style={{ "--slide-delay": `${index * 90}ms` }}
    >
      <div className="day-fixed-head">
        <div className="day-column-header">
          <div>
            <span>{day.label || getDayLabel(day.date)}</span>
            <h3>{day.weekday}</h3>
            <p>{day.date}</p>
          </div>

          <div className="day-progress">
            {day.completed_tasks}/{day.total_tasks}
          </div>
        </div>

        {!isToday && (
          <div className="day-lock-note">
            {day.date < localToday ? "Past day locked" : "Preview only"}
          </div>
        )}

        {isToday && (
          <div className="day-lock-note active">
            Today active: complete or mark missed your tasks.
          </div>
        )}
      </div>

      <div className="day-scroll-area">
        <TaskSection
          title="Study Section"
          emptyText="No new study tasks."
          tasks={day.study_tasks || []}
          dayDate={day.date}
          isToday={isToday}
          onToggle={onToggle}
          onMissed={onMissed}
          section="STUDY"
        />

        <TaskSection
          title="Revision Section"
          emptyText="No revision tasks."
          tasks={day.revision_tasks || []}
          dayDate={day.date}
          isToday={isToday}
          onToggle={onToggle}
          onMissed={onMissed}
          section="REVISION"
          grouped
        />
      </div>
    </article>
  );
}

function TaskSection({
  title,
  emptyText,
  tasks,
  dayDate,
  isToday,
  onToggle,
  onMissed,
  section,
  grouped = false,
}) {
  const groupedTasks = useMemo(() => {
    if (!grouped) return [];

    const map = new Map();

    tasks.forEach((task) => {
      const key = `${task.chapter_id || "chapter"}-${
        task.chapter_name || "Chapter"
      }`;

      if (!map.has(key)) {
        map.set(key, {
          chapter_id: task.chapter_id,
          chapter_name: task.chapter_name || "Chapter",
          tasks: [],
        });
      }

      map.get(key).tasks.push(task);
    });

    return Array.from(map.values());
  }, [tasks, grouped]);

  return (
    <section className="task-section">
      <div className="task-section-title">
        <h4>{title}</h4>
        <span>
          {tasks.length} task{tasks.length === 1 ? "" : "s"}
        </span>
      </div>

      {tasks.length === 0 ? (
        <div className="empty-task small">{emptyText}</div>
      ) : grouped ? (
        <div className="revision-block-list">
          {groupedTasks.map((block) => (
            <article
              key={`${block.chapter_id}-${block.chapter_name}`}
              className="revision-block-card"
            >
              <div className="revision-block-head">
                <span>Revision Block</span>
                <h3>{block.chapter_name}</h3>
                <p>Revise the listed topics from this chapter.</p>
              </div>

              {block.tasks.map((task) => (
                <TaskCard
                  key={task.id}
                  task={task}
                  dayDate={dayDate}
                  isToday={isToday}
                  onToggle={onToggle}
                  onMissed={onMissed}
                  section={section}
                />
              ))}
            </article>
          ))}
        </div>
      ) : (
        tasks.map((task) => (
          <TaskCard
            key={task.id}
            task={task}
            dayDate={dayDate}
            isToday={isToday}
            onToggle={onToggle}
            onMissed={onMissed}
            section={section}
          />
        ))
      )}
    </section>
  );
}

function TaskCard({ task, dayDate, isToday, onToggle, onMissed, section }) {
  const navigate = useNavigate();

  const isCompleted = task.status === "COMPLETED";
  const isMissed = task.status === "MISSED";
  const isRevision = section === "REVISION" || task.section === "REVISION";

  return (
    <article
      className={`smart-task-card ${isCompleted ? "completed" : ""} ${
        isMissed ? "missed" : ""
      } ${!isToday ? "task-locked" : ""}`}
    >
      <div className="task-top">
        <button
          type="button"
          className={`tick-btn ${isCompleted ? "checked" : ""}`}
          onClick={() => onToggle(task.id, isToday)}
          title={isToday ? "Toggle complete" : "Locked"}
        >
          {isCompleted ? "✓" : isToday ? "" : "L"}
        </button>

        <div className="task-info">
          <div className="task-tags">
            <span>{task.task_type || "TASK"}</span>
            <span>{task.difficulty || "Medium"}</span>
            <span>{task.section || section}</span>
            {task.ai_generated && <span>AI</span>}
          </div>

          <h3>{task.topic_name || task.title || "Scheduled Topic"}</h3>
          <p>{task.chapter_name || "Chapter"}</p>
        </div>
      </div>

      <div className="task-meta">
        <span>{task.planned_minutes || 30} min</span>
        {/* /<span>{task.start_time || "--"} - {task.end_time || "--"}</span> */}
        {/* <span>{task.status || "SCHEDULED"}</span> */}
        <span>{task.schedule_date || dayDate}</span>
      </div>

      <p className="task-reason">
        {task.ai_reason || task.reason || "Follow this task as part of your AI plan."}
      </p>

      <div className="task-actions">
        {isToday && !isCompleted && !isMissed && (
          <button
            type="button"
            className="missed-btn"
            onClick={() => onMissed(task.id, isToday)}
          >
            Mark Missed
          </button>
        )}

        {isRevision && task.topic_id && (
          <button
            type="button"
            className="revision-btn"
            onClick={() => navigate(`/revision-plan?topicId=${task.topic_id}`)}
          >
            AI Revision Plan
          </button>
        )}
      </div>

      {!isToday && (
        <small className="task-lock-help">
          This task is locked. Only today&apos;s tasks can be updated.
        </small>
      )}
    </article>
  );
}

function PendingTopicsSidebar({ pendingTopics }) {
  return (
    <div className="pending-sidebar-card">
      <div className="pending-sidebar-head">
        <span>Pending List</span>
        <h3>Topics not completed</h3>
        <p>
          These crossed the weekly deadline. They stay here and will not block
          Monday&apos;s new AI schedule.
        </p>
      </div>

      {pendingTopics.length === 0 ? (
        <div className="pending-empty">No pending topics right now.</div>
      ) : (
        <div className="pending-topic-list">
          {pendingTopics.map((item) => (
            <article key={item.id} className="pending-topic-card">
              <span>{item.subject_name}</span>
              <h4>{item.topic_name}</h4>
              <p>{item.chapter_name}</p>

              <div className="pending-topic-meta">
                <b>Moved {item.carry_count} time(s)</b>
                {item.last_schedule_date && <b>Last: {item.last_schedule_date}</b>}
              </div>

              {item.pending_reason && <small>{item.pending_reason}</small>}
            </article>
          ))}
        </div>
      )}
    </div>
  );
}

function getLocalDateString() {
  const now = new Date();
  const year = now.getFullYear();
  const month = String(now.getMonth() + 1).padStart(2, "0");
  const day = String(now.getDate()).padStart(2, "0");

  return `${year}-${month}-${day}`;
}

function getDayLabel(dateString) {
  const today = getLocalDateString();
  const date = new Date(`${dateString}T00:00:00`);
  const now = new Date(`${today}T00:00:00`);
  const diff = Math.round((date - now) / (1000 * 60 * 60 * 24));

  if (diff === -1) return "Yesterday";
  if (diff === 0) return "Today";
  if (diff === 1) return "Tomorrow";

  return "Plan";
}