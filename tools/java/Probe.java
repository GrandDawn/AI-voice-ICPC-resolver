import java.io.FileInputStream;

import org.icpc.tools.contest.model.IContest;
import org.icpc.tools.contest.model.IInfo;
import org.icpc.tools.contest.model.IState;
import org.icpc.tools.contest.model.ISubmission;
import org.icpc.tools.contest.model.feed.XMLFeedParser;
import org.icpc.tools.contest.model.internal.Contest;

/** 诊断工具：用给定版本的 contestModel.jar 解析一个 legacy XML event feed，并打印关键状态。 */
public class Probe {
	public static void main(String[] args) throws Exception {
		Contest c = XMLFeedParser.importFromStream(new FileInputStream(args[0]), null);

		IInfo info = c.getInfo();
		System.out.println("teams        = " + c.getTeams().length);
		System.out.println("problems     = " + c.getProblems().length);
		System.out.println("submissions  = " + c.getSubmissions().length);
		System.out.println("judgements   = " + c.getJudgements().length);
		System.out.println("judgeTypes   = " + c.getJudgementTypes().length);
		System.out.println("languages    = " + c.getLanguages().length);
		System.out.println("groups       = " + c.getGroups().length);
		System.out.println("awards       = " + c.getAwards().length);

		System.out.println("info         = " + info);
		System.out.println("startTime    = " + c.getStartTime());
		System.out.println("duration     = " + c.getDuration());
		System.out.println("freezeDur    = " + c.getFreezeDuration());
		System.out.println("freezeTime   = " + (c.getDuration() - (c.getFreezeDuration() == null ? 0 : c.getFreezeDuration())));

		IState state = c.getState();
		System.out.println("state        = " + state);
		System.out.println("state.final  = " + (state == null ? "NULL" : state.isFinal()));
		System.out.println("state.frozen = " + (state == null ? "NULL" : state.isFrozen()));
		System.out.println("state.ended  = " + (state == null ? "NULL" : state.isRunning()));

		int unjudged = 0;
		for (ISubmission s : c.getSubmissions()) {
			if (!c.isJudged(s)) {
				if (unjudged < 5)
					System.out.println("  unjudged submission: " + s.getId() + " team=" + s.getTeamId() + " problem="
							+ s.getProblemId() + " contestTime=" + s.getContestTime());
				unjudged++;
			}
		}
		System.out.println("unjudged     = " + unjudged);

		System.out.println("validate     = " + c.validate());
		System.out.println("doneUpdating = " + c.isDoneUpdating());
	}
}
