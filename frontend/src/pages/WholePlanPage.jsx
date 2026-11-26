import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import API from "../api/api";

export default function WholePlanPage() {
  const navigate = useNavigate();

  const [plan, setPlan] = useState(null);
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    fetchWholePlan();
  }, []);

  const fetchWholePlan = async () => {
    try {
      setLoading(true);
      setError("");
      const res = await API.get("/schedule/whole-plan");
      setPlan(res.data);
    } catch (err) {
      console.error(err);
      setError(err?.response?.data?.detail || "Failed to load whole week plan.");
    } finally {
      setLoading(false);
    }
  };

  const regeneratePlan = async () => {
    try {
      setGenerating(true);
      setError("");
      await API.post("/schedule/generate-ai-week");
      await fetchWholePlan();
    } catch (err) {
      console.error(err);
      setError(err?.response?.data?.detail || "Failed to regenerate AI plan.");
    } finally {
      setGenerating(false);
    }
  };

  if (loading) {
    return (
      <div className="smart-schedule-page">
        <div className="schedule-loader">Loading whole week plan...</div>
      </div>
    );
  }

  const days = plan?.days || [];
  const pendingTopics = plan?.pending_topics || [];

  return (
    <div className="smart-schedule-page whole-plan-page">
      <div className="schedule-hero">
        <div>
          <p className="schedule-kicker">OpenAI Weekly Planner</p>
          <h1>Whole Week Plan</h1>
          <p className="schedule-subtitle">
            Monday to Sunday AI-generated plan based on topics, missed tasks, weak chapters, revision time and exam days left.
          </p>
        </div>

        <div className="schedule-actions schedule-actions-group">
          <button onClick={() => navigate("/schedule")}>Back Schedule</button>
          <button onClick={regeneratePlan} disabled={generating}>
            {generating ? "Regenerating..." : "Regenerate AI Plan"}
          </button>
        </div>
      </div>

      {error && <div className="schedule-error">{error}</div>}

      <div className="whole-plan-layout">
        <div className="whole-week-board">
          {days.map((day) => (
            <WeekDayColumn key={day.date} day={day} />
          ))}
        </div>

        <div className="schedule-right">
          <PendingTopicsSidebar pendingTopics={pendingTopics} />
        </div>
      </div>
    </div>
  );
}

function WeekDayColumn({ day }) {
  const tasks = day.tasks || [...(day.study_tasks || []), ...(day.revision_tasks || [])];

  return (
    <div className={`day-column whole-day-column ${day.is_today ? "today-active" : ""}`}>
      <div className="day-column-header">
        <div>
          <span>{day.weekday}</span>
          <h3>{day.date}</h3>
          <p>{day.label}</p>
        </div>

        <div className="day-progress">
          {day.completed_tasks}/{day.total_tasks}
        </div>
      </div>

      {tasks.length === 0 ? (
        <div className="empty-task">No tasks planned.</div>
      ) : (
        tasks.map((task) => (
          <div key={task.id} className={`smart-task-card ${task.status === "COMPLETED" ? "completed" : ""} ${task.status === "MISSED" ? "missed" : ""}`}>
            <div className="task-info">
              <div className="task-tags">
                <span>{task.section}</span>
                <span>{task.task_type}</span>
                {task.ai_generated && <span>AI</span>}
              </div>

              <h3>{task.topic_name || task.title || "Scheduled Topic"}</h3>
              <p>{task.chapter_name}</p>
            </div>

            <div className="task-meta">
              <span>{task.planned_minutes || 30} min</span>
              <span>{task.start_time || "--"} - {task.end_time || "--"}</span>
              <span>{task.status}</span>
            </div>

            <p className="task-reason">{task.ai_reason || task.reason}</p>
          </div>
        ))
      )}
    </div>
  );
}

function PendingTopicsSidebar({ pendingTopics }) {
  return (
    <div className="pending-sidebar-card">
      <div className="pending-sidebar-head">
        <span>Pending List</span>
        <h3>Topics not completed</h3>
        <p>These topics crossed the weekly deadline and stay outside the new Monday schedule.</p>
      </div>

      {pendingTopics.length === 0 ? (
        <div className="pending-empty">No pending topics right now.</div>
      ) : (
        <div className="pending-topic-list">
          {pendingTopics.map((item) => (
            <div key={item.id} className="pending-topic-card">
              <span>{item.subject_name}</span>
              <h4>{item.topic_name}</h4>
              <p>{item.chapter_name}</p>
              <div className="pending-topic-meta">
                <b>Moved {item.carry_count} time(s)</b>
                {item.last_schedule_date && <b>Last: {item.last_schedule_date}</b>}
              </div>
              {item.pending_reason && <small>{item.pending_reason}</small>}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
